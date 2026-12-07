"""Bring the system's books into line with the Treasurer's year-end workbook.

Reads the per-member tabs of the payout schedule workbook (one tab per member,
December to November) and corrects the database so that savings by month,
profit brought forward, social fund dues and loan balances agree with it.

    PYTHONPATH=. python scripts/align_to_treasurer_sheet.py "<workbook.xlsx>"            # dry run
    PYTHONPATH=. python scripts/align_to_treasurer_sheet.py "<workbook.xlsx>" --apply    # post

A dry run does all the work inside a transaction and rolls it back, so the
report it prints is exactly what --apply would do. With --apply the whole run
is committed at the end, or not at all if anything fails. Running it twice is
safe: the second run finds nothing left to correct.

What it posts (every entry is tagged so it can be found and reversed):
  * loan corrections listed in LOAN_FIXES, through the normal loan repair tools;
  * ``profit_brought_forward``: last year's profit that sits inside savings is
    moved out of savings (Dr member savings / Cr Group Equity);
  * ``treasurer_alignment``: one entry per member per month where savings
    differ. A refunded penalty the Treasurer still counts as a penalty goes
    back to Penalties Payable; anything else goes against the account
    "Treasurer Reconciliation Adjustments";
  * ``treasurer_alignment``: social fund due raised or lowered to the sheet's.

Needs openpyxl (pip install openpyxl). Take a database backup before --apply.
"""
from __future__ import annotations

import argparse
import difflib
import re
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import create_engine, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.cycle import Cycle, CycleStatus
from app.models.ledger import AccountType, JournalEntry, JournalLine, LedgerAccount
from app.models.member import MemberProfile
from app.models.transaction import Loan, LoanStatus, Repayment
from app.models.user import User
from app.services.accounting import create_journal_entry
from app.services.loan_repair import (
    adjust_repayment_split, edit_loan_terms, reopen_loan, reverse_repayment,
)
from app.services.profit_share import PROFIT_BF_SOURCE, YEAR_CLOSE_SOURCES
from app.services.transaction_repair import SAVINGS_TO_LOAN_SOURCE, pay_loan_from_savings
from app.services.year_end import build_year_end

ALIGN_SOURCE = "treasurer_alignment"
REASON = "Aligned to the Treasurer's reconciled year-end workbook"
CENTS = Decimal("0.01")
ZERO = Decimal("0.00")
MONTHS = [date(2025, 12, 1)] + [date(2026, m, 1) for m in range(1, 12)]   # tab rows 5..16

# Loan corrections for the 2026 year end, found by comparing each member tab
# with the system. A loan is picked by member tab, disbursement month and
# amount. Steps are skipped when they have already been done.
#   ("interest", X)            set the loan's interest charge to X
#   ("split", "YYYY-MM", p, i) re-split that month's repayment into principal p / interest i
#   ("pay_from_savings", "YYYY-MM", p)  use savings to pay principal p in that month
#   ("reverse_savings_payments",)       undo payments of this loan made from savings
#   ("reopen",)                reopen the loan if it is closed but still owes money
LOAN_FIXES = [
    ("Chulu Collins", "2026-09", 30000, [("split", "2026-10", 300, 1800), ("reopen",)]),
    ("Ndhlovu Gerald", "2026-10", 7500, [("reopen",)]),
    ("Mulongoti Patrick", "2025-12", 20000, [("pay_from_savings", "2026-09", "6993.28")]),
    ("Nyambe Teddy", "2026-01", 21000, [("reverse_savings_payments",), ("reopen",)]),
    ("Nyambe Teddy", "2026-08", 75000, [("reverse_savings_payments",), ("reopen",)]),
    ("Mugala Simon", "2026-05", 26000, [("interest", 3120), ("reopen",)]),
    ("Tembo Sydney", "2026-08", 60000, [("interest", 6000), ("reopen",)]),
    ("Musonda Bwale", "2026-03", None, [("interest", 1000)]),
]


def q2(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENTS, rounding=ROUND_HALF_UP)


def norm(name: str) -> str:
    return " ".join(sorted(re.sub(r"[^a-z ]", "", (name or "").lower()).split()))


def read_workbook(path: str) -> dict:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    tabs = {}
    for ws in wb.worksheets[1:]:
        if (ws["A4"].value or "") != "Month":
            continue
        tabs[ws.title.strip()] = {
            "opening_savings": q2(ws["B3"].value),
            "opening_profit": q2(ws["D3"].value),
            "savings": [q2(ws.cell(r, 2).value) for r in range(5, 17)],
            "penalty": [q2(ws.cell(r, 4).value) for r in range(5, 17)],
            "closing_savings": q2(ws["K16"].value),
            "closing_profit": q2(ws["L16"].value),
            "closing_loan": q2(ws["M16"].value),
            "social_due": q2(ws["B24"].value),
        }
    return tabs


def match_members(db: Session, tabs: dict) -> dict:
    """tab name -> MemberProfile, by name (word order and small spelling
    differences are tolerated)."""
    people = {}
    for m, u in db.query(MemberProfile, User).join(User, MemberProfile.user_id == User.id).all():
        people[norm(f"{u.first_name or ''} {u.last_name or ''}")] = m
    out = {}
    for tab in tabs:
        key = norm(tab)
        if key not in people:
            # also try matching on a subset of the names (e.g. a middle name in the system)
            subset = [k for k in people if set(key.split()) <= set(k.split())]
            close = subset or difflib.get_close_matches(key, list(people), n=1, cutoff=0.85)
            if len(close) != 1:
                print(f"  ! no member found for tab '{tab}' — skipped")
                continue
            print(f"  tab '{tab}' matched to system member '{close[0]}'")
            key = close[0]
        out[tab] = people[key]
    return out


class Books:
    def __init__(self, db: Session, user_id, cycle_id):
        self.db, self.user_id, self.cycle_id = db, user_id, cycle_id
        self.posted = 0

    def member_account(self, member_id, keyword):
        return self.db.query(LedgerAccount).filter(
            LedgerAccount.member_id == member_id, LedgerAccount.account_name.ilike(f"%{keyword}%")
        ).first()

    def org_account(self, code, create_name=None):
        acc = self.db.query(LedgerAccount).filter(LedgerAccount.account_code == code).first()
        if not acc and create_name:
            acc = LedgerAccount(account_code=code, account_name=create_name, account_type=AccountType.EQUITY,
                                description="Differences found when the books were aligned to the Treasurer's workbook")
            self.db.add(acc)
            self.db.flush()
        if not acc:
            raise SystemExit(f"Ledger account {code} is missing.")
        return acc

    def monthly_net(self, account_id) -> dict:
        """{month start: credits - debits}; everything before the year is put in December."""
        rows = (
            self.db.query(JournalEntry.dealing_month, func.sum(JournalLine.credit_amount - JournalLine.debit_amount))
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .filter(
                JournalLine.ledger_account_id == account_id,
                JournalEntry.reversed_by.is_(None),
                func.coalesce(JournalEntry.source_type, "").notin_(YEAR_CLOSE_SOURCES),
                JournalEntry.dealing_month < date(2026, 12, 1),
            )
            .group_by(JournalEntry.dealing_month).all()
        )
        out = defaultdict(lambda: ZERO)
        for d, v in rows:
            out[max(MONTHS[0], date(d.year, d.month, 1))] += Decimal(str(v or 0))
        return out

    def raw_due(self, account) -> Decimal:
        """Debits less credits on a fund account: positive = still due,
        negative = paid more than was required."""
        if not account:
            return ZERO
        d, c = (
            self.db.query(func.coalesce(func.sum(JournalLine.debit_amount), 0), func.coalesce(func.sum(JournalLine.credit_amount), 0))
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .filter(JournalLine.ledger_account_id == account.id, JournalEntry.reversed_by.is_(None)).one()
        )
        return q2(Decimal(str(d)) - Decimal(str(c)))

    def post(self, debit_acc, credit_acc, amount, text, month, source=ALIGN_SOURCE, ref=None):
        create_journal_entry(
            db=self.db, description=text[:255],
            lines=[
                {"account_id": debit_acc.id, "debit_amount": amount, "credit_amount": ZERO, "description": text[:255]},
                {"account_id": credit_acc.id, "debit_amount": ZERO, "credit_amount": amount, "description": text[:255]},
            ],
            dealing_month=month, cycle_id=self.cycle_id, source_type=source, source_ref=ref, created_by=self.user_id,
        )
        self.posted += 1


def fix_loans(db: Session, members: dict, user_id) -> None:
    print("\n1. Loan corrections")
    live = lambda query: query.filter(JournalEntry.reversed_by.is_(None), JournalEntry.reversed_at.is_(None))
    for tab, month, amount, steps in LOAN_FIXES:
        member = members.get(tab)
        if not member:
            print(f"  ! {tab}: member not found — skipped")
            continue
        y, m = map(int, month.split("-"))
        candidates = [
            l for l in db.query(Loan).filter(Loan.member_id == member.id).all()
            if l.disbursement_date and (l.disbursement_date.year, l.disbursement_date.month) == (y, m)
            and (amount is None or q2(l.loan_amount) == q2(amount))
            and live(db.query(JournalEntry).filter(JournalEntry.source_type == "loan_disbursement",
                                                    JournalEntry.source_ref == str(l.id))).first()
        ]
        if len(candidates) != 1:
            print(f"  ! {tab}: expected one loan disbursed {month}" + (f" of K{amount:,}" if amount else "")
                  + f", found {len(candidates)} — skipped, fix by hand")
            continue
        loan = candidates[0]
        tag = f"{tab}, loan of K{loan.loan_amount:,.2f} ({month})"

        def live_reps():
            return live(db.query(Repayment).join(JournalEntry, JournalEntry.id == Repayment.journal_entry_id)
                        .filter(Repayment.loan_id == loan.id)).all()

        for step in steps:
            kind = step[0]
            if kind == "interest":
                target = q2(step[1])
                current = q2(Decimal(str(loan.loan_amount)) * Decimal(str(loan.percentage_interest or 0)) / 100)
                if current != target:
                    rate = (target / Decimal(str(loan.loan_amount)) * 100).quantize(CENTS)
                    edit_loan_terms(db, loan.id, None, rate, REASON, user_id)
                    db.refresh(loan)
                    print(f"  {tag}: interest K{current:,.2f} -> K{target:,.2f} ({rate}%)")
            elif kind == "split":
                yy, mm = map(int, step[1].split("-"))
                new_p, new_i = q2(step[2]), q2(step[3])
                for rep in live_reps():
                    if (rep.repayment_date.year, rep.repayment_date.month) == (yy, mm) \
                            and q2(rep.total_amount) == new_p + new_i and q2(rep.principal_amount) != new_p:
                        adjust_repayment_split(db, rep.id, new_p, new_i, user_id)
                        print(f"  {tag}: {step[1]} repayment re-split to principal K{new_p:,.2f} / interest K{new_i:,.2f}")
            elif kind == "pay_from_savings":
                amount_p = q2(step[2])
                done = any(
                    q2(r.principal_amount) == amount_p and r.journal_entry.source_type == SAVINGS_TO_LOAN_SOURCE
                    for r in live_reps()
                )
                if not done:
                    pay_loan_from_savings(db, member.id, amount_p, ZERO, REASON, user_id, loan_id=loan.id, target_month=step[1])
                    print(f"  {tag}: K{amount_p:,.2f} of savings used to pay the loan in {step[1]}")
            elif kind == "reverse_savings_payments":
                for rep in live_reps():
                    if rep.journal_entry.source_type == SAVINGS_TO_LOAN_SOURCE:
                        reverse_repayment(db, rep.id, user_id)
                        print(f"  {tag}: payment of K{rep.total_amount:,.2f} from savings reversed (savings restored)")
            elif kind == "reopen":
                db.refresh(loan)
                paid_p = sum((Decimal(str(r.principal_amount)) for r in live_reps()), ZERO)
                paid_i = sum((Decimal(str(r.interest_amount)) for r in live_reps()), ZERO)
                interest = q2(Decimal(str(loan.loan_amount)) * Decimal(str(loan.percentage_interest or 0)) / 100)
                owed = max(ZERO, q2(loan.loan_amount) - paid_p) + max(ZERO, interest - paid_i)
                if loan.loan_status == LoanStatus.CLOSED and owed > 0:
                    reopen_loan(db, loan.id, REASON, user_id)
                    print(f"  {tag}: reopened, K{owed:,.2f} still owed")


def align_savings(db: Session, books: Books, tabs: dict, members: dict) -> None:
    print("\n2. Savings by month, and profit brought forward")
    equity = books.org_account("EQUITY")
    for tab, member in members.items():
        data = tabs[tab]
        savings = books.member_account(member.id, "savings")
        if not savings:
            print(f"  ! {tab}: no savings account — skipped")
            continue

        already_bf = db.query(JournalEntry).filter(
            JournalEntry.source_type == PROFIT_BF_SOURCE, JournalEntry.source_ref == str(member.id),
            JournalEntry.reversed_by.is_(None),
        ).first()
        if data["opening_profit"] > 0 and not already_bf:
            books.post(savings, equity, data["opening_profit"],
                       f"Profit brought forward from last year, kept apart from savings — {tab}",
                       MONTHS[0], source=PROFIT_BF_SOURCE, ref=str(member.id))
            print(f"  {tab}: K{data['opening_profit']:,.2f} profit brought forward moved out of savings")

        penalties = books.member_account(member.id, "penalt")
        system = books.monthly_net(savings.id)
        system_pen = books.monthly_net(penalties.id) if penalties else {}
        for i, month in enumerate(MONTHS):
            target = data["savings"][i] + (data["opening_savings"] if i == 0 else ZERO)
            diff = q2(target - system[month])
            if abs(diff) < CENTS:
                continue
            label = month.strftime("%b %Y")
            penalty_gap = data["penalty"][i] - q2(system_pen.get(month, ZERO))
            if diff < 0 and penalties and penalty_gap >= -diff:
                books.post(savings, penalties, -diff,
                           f"{label}: K{-diff:,.2f} is a penalty in the Treasurer's books, not savings — {tab}", month)
                print(f"  {tab} {label}: K{-diff:,.2f} moved from savings back to penalties")
                continue
            recon = books.org_account("RECON_ADJ", "Treasurer Reconciliation Adjustments")
            if diff > 0:
                books.post(recon, savings, diff, f"{label}: savings raised by K{diff:,.2f} to the Treasurer's figure — {tab}", month)
            else:
                books.post(savings, recon, -diff, f"{label}: savings lowered by K{-diff:,.2f} to the Treasurer's figure — {tab}", month)
            print(f"  {tab} {label}: savings {'+' if diff > 0 else '-'}K{abs(diff):,.2f} (system K{system[month]:,.2f}, sheet K{target:,.2f})")


def align_social(db: Session, books: Books, tabs: dict, members: dict) -> None:
    print("\n3. Social and admin fund dues")
    for tab, member in members.items():
        social = books.member_account(member.id, "social fund")
        admin = books.member_account(member.id, "admin fund")
        raw_social, raw_admin = books.raw_due(social), books.raw_due(admin)
        due_now = max(ZERO, raw_social) + max(ZERO, raw_admin)
        target = tabs[tab]["social_due"]
        if abs(target - due_now) < CENTS:
            continue
        month = MONTHS[-1]
        # The sheet has one combined figure. The admin fund due is left as it
        # is where possible and the social fund account takes the difference.
        admin_target = min(max(ZERO, raw_admin), target)
        changes = [(social, raw_social, target - admin_target, "SOC_FUND_REC", "Social")]
        if admin_target != max(ZERO, raw_admin):
            changes.append((admin, raw_admin, admin_target, "ADM_FUND_REC", "Admin"))
        for acc, raw, wanted, code, name in changes:
            if max(ZERO, raw) == wanted:
                continue
            if not acc:
                print(f"  ! {tab}: no {name.lower()} fund account — due not recorded")
                continue
            delta = wanted - raw
            contra = books.org_account(code)
            if delta > 0:
                books.post(acc, contra, delta, f"{name} fund due set to K{wanted:,.2f}, the Treasurer's figure — {tab}", month)
            else:
                books.post(contra, acc, -delta, f"{name} fund due set to K{wanted:,.2f}, the Treasurer's figure — {tab}", month)
        print(f"  {tab}: social/admin due K{due_now:,.2f} -> K{target:,.2f}")


def final_check(db: Session, tabs: dict, members: dict) -> int:
    print("\n4. Check: year-end figures the system now gives, against the workbook")
    cycle = db.query(Cycle).filter(Cycle.status == CycleStatus.ACTIVE).first()
    plan = build_year_end(db, cycle)
    rows = {r["member_id"]: r for r in plan["members"]}
    problems = 0
    for tab, member in members.items():
        r, data = rows.get(str(member.id)), tabs[tab]
        got = {
            "savings": r["savings"] if r else ZERO,
            "profit": r["profit"] if r else ZERO,
            "social due": (r["social_due"] + r["admin_due"]) if r else ZERO,
            "loan due": r["loan_due"] if r else ZERO,
        }
        want = {"savings": data["closing_savings"], "profit": data["closing_profit"],
                "social due": data["social_due"], "loan due": data["closing_loan"]}
        for key in got:
            # Profit can differ by a kwacha or two: the workbook's shares are
            # worked out over a few extra rows of former members.
            tolerance = Decimal("2.00") if key == "profit" else Decimal("0.05")
            if abs(got[key] - want[key]) > tolerance:
                problems += 1
                print(f"  ! {tab}: {key} system K{got[key]:,.2f}, sheet K{want[key]:,.2f} (difference K{got[key] - want[key]:,.2f})")
    t = plan["totals"]
    print(f"  totals now: savings K{t['savings']:,.2f}, profit K{t['profit']:,.2f}, loans due K{t['loan_due']:,.2f}, "
          f"social/admin due K{t['social_due'] + t['admin_due']:,.2f}")
    print(f"  {problems} figure(s) still differ from the workbook." if problems else "  Every member agrees with the workbook.")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("workbook", help="the payout schedule workbook with one tab per member")
    ap.add_argument("--apply", action="store_true", help="post the corrections (default: dry run)")
    ap.add_argument("--database", help="use this database name on the configured server instead of the default")
    args = ap.parse_args()

    url = make_url(settings.DATABASE_URL)
    if args.database:
        url = url.set(database=args.database)
    print(f"Database: {url.database} on {url.host}   Mode: {'APPLY' if args.apply else 'dry run'}")
    if args.apply and input(f"Type the database name ({url.database}) to post the corrections: ").strip() != url.database:
        sys.exit("Not confirmed. Nothing was changed.")

    tabs = read_workbook(args.workbook)
    print(f"{len(tabs)} member tabs read from the workbook")
    if not tabs:
        sys.exit(
            "No member tabs were found in this workbook, so nothing can be compared.\n"
            "Use the payout schedule workbook: the one with a 'Payout summary' tab followed by "
            "one tab per member (for example 'LUBOSS_2026 Payout schedule.xlsx'). Nothing was changed."
        )
    engine = create_engine(url)
    with engine.connect() as conn:
        outer = conn.begin()
        db = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            cycle = db.query(Cycle).filter(Cycle.status == CycleStatus.ACTIVE).first()
            if not cycle or cycle.start_date.year != 2025:
                sys.exit("The active year is not 2026 (December 2025 to November 2026). Nothing was changed.")
            chairman = db.query(User).filter(User.role == "chairman").first()
            if not chairman:
                sys.exit("No Chairman user found to record the entries against.")
            members = match_members(db, tabs)
            books = Books(db, chairman.id, cycle.id)
            fix_loans(db, members, chairman.id)
            align_savings(db, books, tabs, members)
            align_social(db, books, tabs, members)
            db.flush()
            final_check(db, tabs, members)
            print(f"\n{books.posted} adjustment entries" + (" posted." if args.apply else " would be posted."))
            if args.apply:
                db.commit()
                outer.commit()
                print("Committed.")
            else:
                db.close()
                outer.rollback()
                print("Dry run: nothing was changed. Run again with --apply to post.")
        except BaseException:
            db.close()
            outer.rollback()
            raise


if __name__ == "__main__":
    main()
