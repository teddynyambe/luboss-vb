"""Correct the opening balances of a year that has already been closed.

The year-end close first kept back 10% of each member's profit. The rule is
10% of (savings + profit - surcharge). This script finds every member whose
opening balance is below that figure and moves the difference from their
recorded cash payout back into their savings:

    Dr Bank / Cash    Cr member savings      (tagged ``year_close``, dated the
                                              last day of the closed year)

    PYTHONPATH=. python scripts/correct_year_end_retention.py              # dry run
    PYTHONPATH=. python scripts/correct_year_end_retention.py --apply      # post

Rules:
  * Only ever raises an opening balance. A member who chose to leave more in
    the group than the standard retention is not touched.
  * Members who left the group at the close are not touched.
  * No more than the member's recorded payout can be moved. If the payout was
    smaller than the shortfall (their money went to dues and loans), the rest
    is reported and left alone.
  * Loans, dues, profit and surcharge postings of the close are not changed.

A dry run prints exactly what --apply would post. --apply commits everything
or nothing. Running it again afterwards finds nothing left to correct.
Take a database backup before --apply.
"""
from __future__ import annotations

import argparse
import sys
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
from app.models.user import User
from app.services.accounting import create_journal_entry
from app.services.profit_share import YEAR_CLOSE_SOURCES
from app.services.year_end import YEAR_CLOSE, _leaving_reason, financial_year_of

CENTS = Decimal("0.01")
ZERO = Decimal("0.00")


def q2(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENTS, rounding=ROUND_HALF_UP)


def live(query):
    return query.filter(JournalEntry.reversed_by.is_(None), JournalEntry.reversed_at.is_(None))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="post the corrections (default: dry run)")
    ap.add_argument("--database", help="use this database name on the configured server instead of the default")
    ap.add_argument("--retention", default="10", help="retention percent of savings + profit - surcharge (default 10)")
    ap.add_argument("--skip", action="append", default=[], metavar="NAME",
                    help="leave this member alone (part of their name; can be given more than once)")
    args = ap.parse_args()
    pct = Decimal(args.retention)
    if not (0 <= pct <= 100):
        sys.exit("--retention must be between 0 and 100.")
    skips = [s.strip().lower() for s in args.skip if s.strip()]

    url = make_url(settings.DATABASE_URL)
    if args.database:
        url = url.set(database=args.database)
    print(f"Database: {url.database} on {url.host}   Mode: {'APPLY' if args.apply else 'dry run'}   Retention: {pct}%")
    if args.apply and input(f"Type the database name ({url.database}) to post the corrections: ").strip() != url.database:
        sys.exit("Not confirmed. Nothing was changed.")

    engine = create_engine(url)
    with Session(engine) as db:
        last = live(db.query(JournalEntry).filter(JournalEntry.source_type == YEAR_CLOSE)) \
            .order_by(JournalEntry.entry_date.desc()).first()
        if not last:
            sys.exit("No year-end close was found in this database. Nothing was changed.")
        cycle = db.query(Cycle).filter(Cycle.id == last.cycle_id).first()
        _, fy_end = financial_year_of(cycle)
        dealing = fy_end - timedelta(days=1)
        bank = db.query(LedgerAccount).filter(LedgerAccount.account_code == "BANK_CASH").first()
        chairman = db.query(User).filter(User.role == "chairman").first()
        if not bank or not chairman:
            sys.exit("Bank / Cash account or Chairman user is missing. Nothing was changed.")
        print(f"Closed year: {cycle.year} (ended {dealing:%d %B %Y})\n")

        # Left at this close and still inactive (the history row alone is not
        # enough: it stays behind if a close was undone and done again).
        leavers = {
            h.member_profile_id for h in
            db.query(MemberStatusHistory).filter(MemberStatusHistory.reason == _leaving_reason(cycle)).all()
        } & {m_id for (m_id,) in db.query(MemberProfile.id).filter(MemberProfile.status == MemberStatus.INACTIVE)}
        names = {
            m.id: f"{(u.last_name or '').strip().title()} {(u.first_name or '').strip().title()}".strip()
            for m, u in db.query(MemberProfile, User).join(User, MemberProfile.user_id == User.id).all()
        }
        savings_accounts = {
            a.member_id: a for a in db.query(LedgerAccount).filter(
                LedgerAccount.member_id.isnot(None), LedgerAccount.account_name.ilike("%savings%")
            ).order_by(LedgerAccount.id.desc()).all()
        }

        entries_by_member: dict = {}
        for je in live(db.query(JournalEntry).filter(
            JournalEntry.cycle_id == cycle.id, JournalEntry.source_type == YEAR_CLOSE
        )).all():
            try:
                member_id = UUID((je.source_ref or "").split(":")[-1])
            except ValueError:
                continue
            entries_by_member.setdefault(member_id, []).append(je.id)

        def line_sum(entry_ids, account_id, column):
            return q2(db.query(func.coalesce(func.sum(column), 0)).filter(
                JournalLine.journal_entry_id.in_(entry_ids), JournalLine.ledger_account_id == account_id
            ).scalar())

        def savings_balance(account_id, with_close: bool) -> Decimal:
            query = live(
                db.query(func.coalesce(func.sum(JournalLine.credit_amount - JournalLine.debit_amount), 0))
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .filter(JournalLine.ledger_account_id == account_id, JournalEntry.dealing_month < fy_end)
            )
            if not with_close:
                close_ids = live(db.query(JournalEntry.id).filter(
                    JournalEntry.cycle_id == cycle.id, JournalEntry.source_type.in_(YEAR_CLOSE_SOURCES)
                ))
                query = query.filter(JournalEntry.id.notin_(close_ids))
            return q2(query.scalar())

        head = f"{'Member':<28}{'Savings':>13}{'Net profit':>13}{'Should keep':>13}{'Opening now':>13}{'Payout now':>13}{'Move':>12}  Note"
        print(head); print("-" * len(head))
        plan, total_move, total_short, skipped = [], ZERO, ZERO, []
        for member_id in sorted(entries_by_member, key=lambda m: names.get(m, "").lower()):
            name = names.get(member_id, str(member_id))
            acc = savings_accounts.get(member_id)
            if not acc:
                continue
            if member_id in leavers:
                skipped.append(f"{name} (left the group)"); continue
            if any(s in name.lower() for s in skips):
                skipped.append(f"{name} (--skip)"); continue
            ids = entries_by_member[member_id]
            returned = line_sum(ids, bank.id, JournalLine.debit_amount)      # earlier corrections
            payout = line_sum(ids, bank.id, JournalLine.credit_amount) - returned
            net_profit = line_sum(ids, acc.id, JournalLine.credit_amount) - returned   # already after surcharge
            savings = savings_balance(acc.id, with_close=False)
            opening = savings_balance(acc.id, with_close=True)
            target = q2(max(ZERO, savings + net_profit) * pct / 100)
            shortfall = target - opening
            if shortfall <= 0:
                continue
            move = min(shortfall, max(ZERO, payout))
            left = shortfall - move
            note = f"K{left:,.2f} not covered: payout too small" if left > 0 else ""
            print(f"{name[:27]:<28}{savings:>13,.2f}{net_profit:>13,.2f}{target:>13,.2f}{opening:>13,.2f}{payout:>13,.2f}{move:>12,.2f}  {note}")
            total_move += move; total_short += left
            if move > 0:
                plan.append((member_id, name, acc, move, opening + move, payout - move))

        print("-" * len(head))
        print(f"{len(plan)} member(s) to correct. Payouts go down and opening balances go up by K{total_move:,.2f} in total.")
        if total_short > 0:
            print(f"K{total_short:,.2f} could not be moved because those members' payouts were too small.")
        if skipped:
            print("Not touched: " + ", ".join(skipped) + ".")
        if not plan:
            print("Nothing to correct."); return
        if not args.apply:
            print("\nDry run: nothing was changed. Run again with --apply to post."); return

        try:
            for member_id, name, acc, move, new_opening, new_payout in plan:
                text = f"Year {cycle.year} close correction: retention is {pct}% of savings plus profit"
                create_journal_entry(
                    db=db,
                    description=(
                        f"Year {cycle.year} close correction — {name}: K{move:,.2f} of payout kept as opening balance "
                        f"(payout K{new_payout:,.2f}, opening balance K{new_opening:,.2f})"
                    )[:255],
                    lines=[
                        {"account_id": bank.id, "debit_amount": move, "credit_amount": ZERO, "description": text},
                        {"account_id": acc.id, "debit_amount": ZERO, "credit_amount": move, "description": text},
                    ],
                    dealing_month=dealing, cycle_id=cycle.id,
                    source_type=YEAR_CLOSE, source_ref=f"{cycle.id}:{member_id}"[:100],
                    created_by=chairman.id, commit=False,
                )
            db.commit()
        except Exception:
            db.rollback()
            raise
        print(f"\nPosted {len(plan)} correction entries. Run the script again to check: it should find nothing.")


if __name__ == "__main__":
    main()
