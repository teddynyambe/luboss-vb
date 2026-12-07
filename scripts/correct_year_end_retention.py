"""Correct a year that has already been closed.

Two things went wrong at the close of the year, and this script puts both right:

1. Loans the close missed. The Treasurer's alignment reopened some loans that
   were not fully paid, but the background job closed them again before the
   year was closed, so the close did not collect them. For each such loan the
   amount still owing is now paid from the member's money, as the close would
   have done (interest first): out of their recorded cash payout first, then
   out of their opening balance, but never below the retention. Whatever
   cannot be paid stays on the loan, which is reopened.

2. The retention. The close kept back 10% of each member's profit. The rule
   is 10% of (savings + profit - surcharge). Every member whose opening
   balance is below that has the difference moved from their recorded cash
   payout back into their savings.

    PYTHONPATH=. python scripts/correct_year_end_retention.py              # dry run
    PYTHONPATH=. python scripts/correct_year_end_retention.py --apply      # post

Entries are tagged ``year_close`` / ``year_close_loan`` and dated the last day
of the closed year, so they show as part of the close.

Rules:
  * An opening balance is only lowered to pay a missed loan. Otherwise it is
    only ever raised: a member who chose to leave more in the group than the
    standard retention keeps it.
  * Members who left the group at the close are not touched in step 2.
  * No more than a member's recorded payout can be moved back.
  * Other loans, dues, profit and surcharge postings of the close are not changed.

A dry run does all the work in a transaction and rolls it back, so what it
prints is exactly what --apply would do. --apply commits everything or
nothing. Running it again afterwards finds nothing left to correct.

Deploy the fixed background job (app/services/scheduler.py) BEFORE --apply,
or a reopened loan can be closed again. Take a database backup first.
"""
from __future__ import annotations

import argparse
import re
import sys
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from sqlalchemy import create_engine, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.cycle import Cycle
from app.models.ledger import JournalEntry, JournalLine, LedgerAccount
from app.models.member import MemberProfile, MemberStatus, MemberStatusHistory
from app.models.transaction import Loan, LoanStatus, Repayment
from app.models.user import User
from app.services.accounting import create_journal_entry
from app.services.profit_share import YEAR_CLOSE_SOURCES
from app.services.year_end import YEAR_CLOSE, YEAR_CLOSE_LOAN, _leaving_reason, financial_year_of

CENTS = Decimal("0.01")
ZERO = Decimal("0.00")

# The loans the Treasurer's alignment reopened: (member, month given out, amount).
REOPENED_LOANS = [
    ("Chulu Collins", "2026-09", 30000),
    ("Ndhlovu Gerald", "2026-10", 7500),
    ("Nyambe Teddy", "2026-01", 21000),
    ("Nyambe Teddy", "2026-08", 75000),
    ("Mugala Simon", "2026-05", 26000),
    ("Tembo Sydney", "2026-08", 60000),
]


def q2(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENTS, rounding=ROUND_HALF_UP)


def norm(name: str) -> str:
    return " ".join(sorted(re.sub(r"[^a-z ]", "", (name or "").lower()).split()))


def live(query):
    return query.filter(JournalEntry.reversed_by.is_(None), JournalEntry.reversed_at.is_(None))


class Close:
    """The closed year and each member's figures in it, read from the ledger."""

    def __init__(self, db: Session, pct: Decimal):
        self.db, self.pct = db, pct
        last = live(db.query(JournalEntry).filter(JournalEntry.source_type == YEAR_CLOSE)) \
            .order_by(JournalEntry.entry_date.desc()).first()
        if not last:
            sys.exit("No year-end close was found in this database. Nothing was changed.")
        self.cycle = db.query(Cycle).filter(Cycle.id == last.cycle_id).first()
        _, self.fy_end = financial_year_of(self.cycle)
        self.dealing = self.fy_end - timedelta(days=1)
        self.bank = db.query(LedgerAccount).filter(LedgerAccount.account_code == "BANK_CASH").first()
        self.chairman = db.query(User).filter(User.role == "chairman").first()
        if not self.bank or not self.chairman:
            sys.exit("Bank / Cash account or Chairman user is missing. Nothing was changed.")
        self.members = {}
        self.names = {}
        for m, u in db.query(MemberProfile, User).join(User, MemberProfile.user_id == User.id).all():
            self.members[m.id] = m
            self.names[m.id] = f"{(u.last_name or '').strip().title()} {(u.first_name or '').strip().title()}".strip()
        self.by_name = {norm(n): mid for mid, n in self.names.items()}
        self.savings_accounts = {
            a.member_id: a for a in db.query(LedgerAccount).filter(
                LedgerAccount.member_id.isnot(None), LedgerAccount.account_name.ilike("%savings%")
            ).order_by(LedgerAccount.id.desc()).all()
        }

    def closed_member_ids(self) -> list:
        ids = set()
        for (ref,) in live(self.db.query(JournalEntry.source_ref).filter(
            JournalEntry.cycle_id == self.cycle.id, JournalEntry.source_type == YEAR_CLOSE
        )).all():
            try:
                ids.add(UUID((ref or "").split(":")[-1]))
            except ValueError:
                pass
        return sorted(ids, key=lambda m: self.names.get(m, "").lower())

    def figures(self, member_id) -> dict:
        """savings (before the close), net profit credited, payout, opening balance, retention due."""
        db, acc = self.db, self.savings_accounts[member_id]
        ids = [i for (i,) in live(db.query(JournalEntry.id).filter(
            JournalEntry.cycle_id == self.cycle.id, JournalEntry.source_type == YEAR_CLOSE,
            JournalEntry.source_ref == f"{self.cycle.id}:{member_id}"[:100],
        )).all()]

        def line_sum(account_id, column):
            if not ids:
                return ZERO
            return q2(db.query(func.coalesce(func.sum(column), 0)).filter(
                JournalLine.journal_entry_id.in_(ids), JournalLine.ledger_account_id == account_id
            ).scalar())

        def balance(with_close: bool) -> Decimal:
            query = live(
                db.query(func.coalesce(func.sum(JournalLine.credit_amount - JournalLine.debit_amount), 0))
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .filter(JournalLine.ledger_account_id == acc.id, JournalEntry.dealing_month < self.fy_end)
            )
            if not with_close:
                query = query.filter(JournalEntry.id.notin_(live(db.query(JournalEntry.id).filter(
                    JournalEntry.cycle_id == self.cycle.id, JournalEntry.source_type.in_(YEAR_CLOSE_SOURCES)
                ))))
            return q2(query.scalar())

        returned = line_sum(self.bank.id, JournalLine.debit_amount)            # payout moved back by corrections
        savings = balance(False)
        net_profit = line_sum(acc.id, JournalLine.credit_amount) - returned    # already after the surcharge
        return {
            "savings": savings,
            "net_profit": net_profit,
            "payout": line_sum(self.bank.id, JournalLine.credit_amount) - returned,
            "opening": balance(True),
            "retention": q2(max(ZERO, savings + net_profit) * self.pct / 100),
        }

    def move_payout_to_savings(self, member_id, amount, why: str) -> None:
        f = self.figures(member_id)
        text = f"Year {self.cycle.year} close correction: {why}"
        create_journal_entry(
            db=self.db,
            description=(
                f"Year {self.cycle.year} close correction — {self.names[member_id]}: K{amount:,.2f} of payout "
                f"moved back to savings ({why}); payout now K{f['payout'] - amount:,.2f}"
            )[:255],
            lines=[
                {"account_id": self.bank.id, "debit_amount": amount, "credit_amount": ZERO, "description": text},
                {"account_id": self.savings_accounts[member_id].id, "debit_amount": ZERO, "credit_amount": amount, "description": text},
            ],
            dealing_month=self.dealing, cycle_id=self.cycle.id,
            source_type=YEAR_CLOSE, source_ref=f"{self.cycle.id}:{member_id}"[:100],
            created_by=self.chairman.id, commit=False,
        )
        self.db.flush()


def collect_missed_loans(c: Close) -> None:
    db = c.db
    print("1. Loans the close missed")
    loans_rec = db.query(LedgerAccount).filter(
        LedgerAccount.account_code.like("LOANS_RECEIVABLE%"), LedgerAccount.member_id.is_(None)
    ).first()
    interest_rec = db.query(LedgerAccount).filter(LedgerAccount.account_code == "INTEREST_RECEIVABLE").first() \
        or db.query(LedgerAccount).filter(LedgerAccount.account_code == "INTEREST_INCOME").first()
    done = 0
    for who, month, amount in REOPENED_LOANS:
        member_id = c.by_name.get(norm(who))
        tag = f"{who}, loan of K{amount:,.2f} ({month})"
        if not member_id or member_id not in c.savings_accounts:
            print(f"  ! {tag}: member not found — skipped, check by hand"); continue
        y, m = map(int, month.split("-"))
        loans = [
            l for l in db.query(Loan).filter(Loan.member_id == member_id).all()
            if l.disbursement_date and (l.disbursement_date.year, l.disbursement_date.month) == (y, m)
            and q2(l.loan_amount) == q2(amount)
            and live(db.query(JournalEntry).filter(
                JournalEntry.source_type == "loan_disbursement", JournalEntry.source_ref == str(l.id))).first()
        ]
        if len(loans) != 1:
            print(f"  ! {tag}: expected one loan, found {len(loans)} — skipped, check by hand"); continue
        loan = loans[0]
        paid_p, paid_i = live(
            db.query(func.coalesce(func.sum(Repayment.principal_amount), 0),
                     func.coalesce(func.sum(Repayment.interest_amount), 0))
            .join(JournalEntry, JournalEntry.id == Repayment.journal_entry_id)
            .filter(Repayment.loan_id == loan.id)
        ).one()
        expected_i = q2(q2(loan.loan_amount) * Decimal(str(loan.percentage_interest or 0)) / 100)
        owe_p = max(ZERO, q2(loan.loan_amount) - q2(paid_p))
        owe_i = max(ZERO, expected_i - q2(paid_i))
        owed = owe_p + owe_i
        if owed <= CENTS:
            print(f"  ok   {tag}: fully paid"); continue
        if loan.loan_status != LoanStatus.CLOSED:
            print(f"  ok   {tag}: still open with K{owed:,.2f} owing, carried into the new year"); continue

        f = c.figures(member_id)
        can_pay = max(ZERO, f["opening"] + f["payout"] - f["retention"])
        pay = min(owed, can_pay)
        from_payout = min(pay, max(ZERO, f["payout"]))
        pay_i = min(owe_i, pay)
        pay_p = pay - pay_i
        left = owed - pay
        print(f"  FIX  {tag}: closed with K{owed:,.2f} still owing. "
              f"Paid from the member's money K{pay:,.2f} (K{from_payout:,.2f} out of the payout, "
              f"K{pay - from_payout:,.2f} out of the opening balance)"
              + (f"; K{left:,.2f} stays owing and the loan is reopened." if left > 0 else "."))
        if from_payout > 0:
            c.move_payout_to_savings(member_id, from_payout, "used to pay a loan the close missed")
        if pay > 0:
            lines = [{
                "account_id": c.savings_accounts[member_id].id, "debit_amount": pay, "credit_amount": ZERO,
                "description": f"Year {c.cycle.year} close: loan paid from savings (principal K{pay_p:,.2f}, interest K{pay_i:,.2f})",
            }]
            if pay_p > 0:
                lines.append({"account_id": loans_rec.id, "debit_amount": ZERO, "credit_amount": pay_p,
                              "description": "Loan principal repayment (year-end close correction)"})
            if pay_i > 0:
                lines.append({"account_id": interest_rec.id, "debit_amount": ZERO, "credit_amount": pay_i,
                              "description": "Interest collected (year-end close correction)"})
            rep_id = uuid.uuid4()
            je = create_journal_entry(
                db=db,
                description=(f"Year {c.cycle.year} close correction — {c.names[member_id]}: loan {str(loan.id)[:8]} "
                             f"paid K{pay:,.2f} from savings [was:closed]")[:255],
                lines=lines, dealing_month=c.dealing, cycle_id=c.cycle.id,
                source_type=YEAR_CLOSE_LOAN, source_ref=str(rep_id),
                created_by=c.chairman.id, commit=False,
            )
            db.add(Repayment(
                id=rep_id, loan_id=loan.id, repayment_date=c.dealing,
                principal_amount=pay_p, interest_amount=pay_i, total_amount=pay, journal_entry_id=je.id,
            ))
        if left > 0:
            loan.loan_status = LoanStatus.OPEN
        db.flush()
        done += 1
    print(f"  {done} loan(s) corrected.\n")


def correct_retention(c: Close, skips: list) -> None:
    db = c.db
    print(f"2. Retention: {c.pct}% of (savings + profit - surcharge)")
    # Left at this close and still inactive (the history row alone is not
    # enough: it stays behind if a close was undone and done again).
    leavers = {
        h.member_profile_id for h in
        db.query(MemberStatusHistory).filter(MemberStatusHistory.reason == _leaving_reason(c.cycle)).all()
    } & {mid for mid, m in c.members.items() if m.status == MemberStatus.INACTIVE}

    head = f"  {'Member':<28}{'Savings':>13}{'Net profit':>13}{'Should keep':>13}{'Opening now':>13}{'Payout now':>13}{'Move':>12}  Note"
    print(head); print("  " + "-" * (len(head) - 2))
    count, total_move, total_short, skipped = 0, ZERO, ZERO, []
    for member_id in c.closed_member_ids():
        name = c.names.get(member_id, str(member_id))
        if member_id not in c.savings_accounts:
            continue
        if member_id in leavers:
            skipped.append(f"{name} (left the group)"); continue
        if any(s in name.lower() for s in skips):
            skipped.append(f"{name} (--skip)"); continue
        f = c.figures(member_id)
        shortfall = f["retention"] - f["opening"]
        if shortfall <= 0:
            continue
        move = min(shortfall, max(ZERO, f["payout"]))
        left = shortfall - move
        note = f"K{left:,.2f} not covered: payout too small" if left > 0 else ""
        print(f"  {name[:27]:<28}{f['savings']:>13,.2f}{f['net_profit']:>13,.2f}{f['retention']:>13,.2f}"
              f"{f['opening']:>13,.2f}{f['payout']:>13,.2f}{move:>12,.2f}  {note}")
        total_short += left
        if move > 0:
            c.move_payout_to_savings(member_id, move, f"retention is {c.pct}% of savings plus profit")
            total_move += move; count += 1
    print("  " + "-" * (len(head) - 2))
    print(f"  {count} member(s) corrected. Payouts go down and opening balances go up by K{total_move:,.2f} in total.")
    if total_short > 0:
        print(f"  K{total_short:,.2f} could not be moved because those members' payouts were too small.")
    if skipped:
        print("  Not touched: " + ", ".join(skipped) + ".")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="post the corrections (default: dry run)")
    ap.add_argument("--database", help="use this database name on the configured server instead of the default")
    ap.add_argument("--retention", default="10", help="retention percent of savings + profit - surcharge (default 10)")
    ap.add_argument("--skip", action="append", default=[], metavar="NAME",
                    help="leave this member's retention alone (part of their name; can be given more than once)")
    args = ap.parse_args()
    pct = Decimal(args.retention)
    if not (0 <= pct <= 100):
        sys.exit("--retention must be between 0 and 100.")
    skips = [s.strip().lower() for s in args.skip if s.strip()]

    url = make_url(settings.DATABASE_URL)
    if args.database:
        url = url.set(database=args.database)
    print(f"Database: {url.database} on {url.host}   Mode: {'APPLY' if args.apply else 'dry run'}")
    if args.apply and input(f"Type the database name ({url.database}) to post the corrections: ").strip() != url.database:
        sys.exit("Not confirmed. Nothing was changed.")

    engine = create_engine(url)
    with Session(engine) as db:
        try:
            c = Close(db, pct)
            print(f"Closed year: {c.cycle.year} (ended {c.dealing:%d %B %Y})\n")
            collect_missed_loans(c)
            correct_retention(c, skips)
            if args.apply:
                db.commit()
                print("\nPosted. Run the script again to check: it should find nothing to correct.")
            else:
                db.rollback()
                print("\nDry run: nothing was changed. Run again with --apply to post.")
        except BaseException:
            db.rollback()
            raise


if __name__ == "__main__":
    main()
