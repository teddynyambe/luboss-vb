"""Set every member's opening balance for the new year to the Treasurer's sheet.

Reads a workbook with one row per member (member name in the first column,
"Opening balance" in another, as in "2027 Opening balances LUBOSS.xlsx") and
corrects the year-end close that has already been posted, so that each
member's savings at the start of the new year equal the sheet.

    PYTHONPATH=. python scripts/set_opening_balances.py "<workbook.xlsx>"            # dry run
    PYTHONPATH=. python scripts/set_opening_balances.py "<workbook.xlsx>" --apply    # post

What it does, in this order:

1. Loans the close missed (closed again by the background job before the year
   was closed) are paid from the member's money, exactly as
   ``correct_year_end_retention.py`` does. This script does that step itself,
   so the other script does not need to be run as well.

2. For each member on the sheet:
   * opening balance too LOW in the system: the difference is moved from their
     recorded cash payout back into savings (Dr Bank / Cr savings). If the
     payout is smaller than the difference, a remainder of up to K5 (rounding
     between the sheet and the system) is posted against "Treasurer
     Reconciliation Adjustments"; anything bigger is reported and left.
   * opening balance too HIGH in the system: the difference comes out of
     savings and goes, in this order, to the member's unpaid social and admin
     fund dues, then their open loans (interest first, oldest loan first),
     and whatever is left is added to their recorded cash payout.

Entries are tagged ``year_close`` / ``year_close_loan`` and dated the last day
of the closed year, so they show as part of the close.

A dry run does all the work in a transaction and rolls it back, so what it
prints is exactly what --apply would do. --apply commits everything or
nothing. Running it again afterwards finds nothing left to correct.

Deploy the fixed background job (app/services/scheduler.py) before --apply.
Needs openpyxl (pip install openpyxl). Take a database backup before --apply.
"""
from __future__ import annotations

import argparse
import difflib
import sys
import uuid
from decimal import Decimal

from sqlalchemy import create_engine, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.ledger import JournalEntry, JournalLine, LedgerAccount
from app.models.transaction import LoanStatus, Repayment
from app.services.accounting import create_journal_entry
from app.services.year_end import (
    YEAR_CLOSE, YEAR_CLOSE_LOAN, _account_totals, _member_accounts, _running_loans, financial_year_of,
)
from scripts.correct_year_end_retention import CENTS, ZERO, Close, collect_missed_loans, norm, q2


def read_sheet(path: str) -> list:
    """[(name, opening balance, note)] from the first sheet that has an
    'Opening balance' heading."""
    try:
        import openpyxl
    except ImportError:
        sys.exit("openpyxl is not installed. Run: pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        for h, header in enumerate(rows[:10]):
            cells = [str(v).strip().lower() if v is not None else "" for v in header]
            if "opening balance" not in cells:
                continue
            col = cells.index("opening balance")
            out, stated_total = [], None
            for row in rows[h + 1:]:
                name = row[0]
                if not isinstance(name, str) or not name.strip():
                    # blank rows, and the total row at the bottom
                    if col < len(row) and isinstance(row[col], (int, float)):
                        stated_total = q2(row[col])
                    continue
                value = row[col] if col < len(row) else None
                if not isinstance(value, (int, float)):
                    sys.exit(f"'{name}' has no number in the Opening balance column. Nothing was changed.")
                note = next((str(v).strip() for v in row[col + 1:] if isinstance(v, str) and v.strip()), "")
                out.append((name.strip(), q2(value), note))
            added = sum((t for _, t, _ in out), ZERO)
            if stated_total is not None and abs(stated_total - added) >= CENTS:
                print(f"  ! The total typed at the bottom of the sheet is K{stated_total:,.2f}, but the member rows "
                      f"add up to K{added:,.2f} (K{stated_total - added:,.2f} apart). The member rows are used.")
            return out
    sys.exit("No 'Opening balance' column was found in this workbook. Nothing was changed.")


def match(c: Close, rows: list) -> list:
    """[(member_id, sheet name, target, note)]; stops if a name cannot be matched."""
    out, problems, seen = [], [], {}
    for name, target, note in rows:
        key = norm(name)
        if key not in c.by_name:
            subset = [k for k in c.by_name if set(key.split()) <= set(k.split())]
            close = subset or difflib.get_close_matches(key, list(c.by_name), n=1, cutoff=0.8)
            if len(close) != 1:
                problems.append(f"'{name}': no member with that name"); continue
            print(f"  sheet name '{name}' matched to system member '{c.names[c.by_name[close[0]]]}'")
            key = close[0]
        member_id = c.by_name[key]
        if member_id in seen:
            problems.append(f"'{name}' and '{seen[member_id]}' both match the same member"); continue
        if member_id not in c.savings_accounts:
            problems.append(f"'{name}': member has no savings account"); continue
        seen[member_id] = name
        out.append((member_id, name, target, note))
    if problems:
        sys.exit("Could not match every name on the sheet. Nothing was changed.\n  " + "\n  ".join(problems))
    return out


def lower_opening(c: Close, member_id, excess: Decimal, fy) -> str:
    """Take ``excess`` out of the member's savings: dues, then open loans, then payout."""
    db, savings_acc = c.db, c.savings_accounts[member_id]
    label, name = c.cycle.year, c.names[member_id]
    parts, lines, left = [], [], excess

    def move(credit_acc, amount, text):
        lines.append({"account_id": savings_acc.id, "debit_amount": amount, "credit_amount": ZERO, "description": text})
        lines.append({"account_id": credit_acc.id, "debit_amount": ZERO, "credit_amount": amount, "description": text})

    accs = _member_accounts(db).get(member_id, {})
    due_totals = _account_totals(db, [accs[k].id for k in ("social", "admin") if k in accs])
    for key, word in (("social", "social fund"), ("admin", "admin fund")):
        if key not in accs or left <= 0:
            continue
        d, cr = due_totals.get(accs[key].id, (ZERO, ZERO))
        pay = min(left, max(ZERO, q2(d - cr)))
        if pay > 0:
            move(accs[key], pay, f"Year {label} close: {word} due paid from savings")
            parts.append(f"K{pay:,.2f} to {word} due"); left -= pay

    owing, _ = _running_loans(db, *fy)
    loan_parts = []
    for l in owing.get(member_id, []):
        if left <= 0:
            break
        pay_i = min(l["interest"], left); left -= pay_i
        pay_p = min(l["principal"], left); left -= pay_p
        if pay_i + pay_p > 0:
            loan_parts.append((l, pay_p, pay_i))

    if left > 0:
        move(c.bank, left, f"Year {label} payout")
        parts.append(f"K{left:,.2f} added to payout")
    if lines:
        create_journal_entry(
            db=db,
            description=f"Year {label} close correction — {name}: opening balance set to the Treasurer's sheet"[:255],
            lines=lines, dealing_month=c.dealing, cycle_id=c.cycle.id,
            source_type=YEAR_CLOSE, source_ref=f"{c.cycle.id}:{member_id}"[:100],
            created_by=c.chairman.id, commit=False,
        )
    loans_rec = db.query(LedgerAccount).filter(
        LedgerAccount.account_code.like("LOANS_RECEIVABLE%"), LedgerAccount.member_id.is_(None)).first()
    interest_rec = db.query(LedgerAccount).filter(LedgerAccount.account_code == "INTEREST_RECEIVABLE").first() \
        or db.query(LedgerAccount).filter(LedgerAccount.account_code == "INTEREST_INCOME").first()
    for l, pay_p, pay_i in loan_parts:
        loan, total = l["loan"], pay_p + pay_i
        loan_lines = [{
            "account_id": savings_acc.id, "debit_amount": total, "credit_amount": ZERO,
            "description": f"Year {label} close: loan paid from savings (principal K{pay_p:,.2f}, interest K{pay_i:,.2f})",
        }]
        if pay_p > 0:
            loan_lines.append({"account_id": loans_rec.id, "debit_amount": ZERO, "credit_amount": pay_p,
                               "description": "Loan principal repayment (year-end close correction)"})
        if pay_i > 0:
            loan_lines.append({"account_id": interest_rec.id, "debit_amount": ZERO, "credit_amount": pay_i,
                               "description": "Interest collected (year-end close correction)"})
        rep_id = uuid.uuid4()
        je = create_journal_entry(
            db=db,
            description=(f"Year {label} close correction — {name}: loan {str(loan.id)[:8]} paid K{total:,.2f} "
                         f"from savings [was:{loan.loan_status.value}]")[:255],
            lines=loan_lines, dealing_month=c.dealing, cycle_id=c.cycle.id,
            source_type=YEAR_CLOSE_LOAN, source_ref=str(rep_id), created_by=c.chairman.id, commit=False,
        )
        db.add(Repayment(id=rep_id, loan_id=loan.id, repayment_date=c.dealing, principal_amount=pay_p,
                         interest_amount=pay_i, total_amount=total, journal_entry_id=je.id))
        if pay_p == l["principal"] and pay_i == l["interest"]:
            loan.loan_status = LoanStatus.CLOSED
        parts.append(f"K{total:,.2f} to loan of K{loan.loan_amount:,.2f}")
    db.flush()
    return ", ".join(parts)


ROUNDING_LIMIT = Decimal("5.00")


def post_rounding(c: Close, member_id, amount: Decimal) -> None:
    """A few ngwee/kwacha between the sheet and the system that no payout can cover."""
    db = c.db
    recon = db.query(LedgerAccount).filter(LedgerAccount.account_code == "RECON_ADJ").first()
    if not recon:
        from app.models.ledger import AccountType
        recon = LedgerAccount(account_code="RECON_ADJ", account_name="Treasurer Reconciliation Adjustments",
                              account_type=AccountType.EQUITY)
        db.add(recon); db.flush()
    text = f"Year {c.cycle.year} close correction: rounding to the Treasurer's opening balance"
    create_journal_entry(
        db=db, description=f"{text} — {c.names[member_id]}"[:255],
        lines=[
            {"account_id": recon.id, "debit_amount": amount, "credit_amount": ZERO, "description": text},
            {"account_id": c.savings_accounts[member_id].id, "debit_amount": ZERO, "credit_amount": amount, "description": text},
        ],
        dealing_month=c.dealing, cycle_id=c.cycle.id,
        # tagged as part of the close, so it does not change November's savings
        source_type=YEAR_CLOSE, source_ref=f"{c.cycle.id}:{member_id}"[:100],
        created_by=c.chairman.id, commit=False,
    )
    db.flush()


def set_openings(c: Close, matched: list) -> bool:
    print("2. Opening balances from the sheet")
    fy = financial_year_of(c.cycle)
    head = f"  {'Member':<28}{'Sheet':>13}{'System':>13}{'Change':>13}  What happens"
    print(head); print("  " + "-" * 100)
    changed, uncovered = 0, ZERO
    for member_id, sheet_name, target, note in matched:
        f = c.figures(member_id)
        diff = target - f["opening"]
        if abs(diff) < CENTS:
            continue
        if diff > 0:
            move = min(diff, max(ZERO, f["payout"]))
            if move > 0:
                c.move_payout_to_savings(member_id, move, "opening balance set to the Treasurer's sheet")
            what = f"K{move:,.2f} moved from payout to savings (payout K{f['payout']:,.2f} -> K{f['payout'] - move:,.2f})"
            rest = diff - move
            if 0 < rest <= ROUNDING_LIMIT:
                post_rounding(c, member_id, rest)
                what += f"; K{rest:,.2f} rounding posted against Treasurer Reconciliation Adjustments"
            elif rest > 0:
                uncovered += rest
                what += f"; K{rest:,.2f} NOT covered: payout too small"
        else:
            what = lower_opening(c, member_id, -diff, fy)
        changed += 1
        print(f"  {c.names[member_id][:27]:<28}{target:>13,.2f}{f['opening']:>13,.2f}{diff:>13,.2f}  {what}"
              + (f"  [sheet: {note}]" if note else ""))
    print("  " + "-" * 100)
    print(f"  {changed} member(s) changed.")

    on_sheet = {m for m, *_ in matched}
    others = [c.names[m] for m in c.closed_member_ids() if m not in on_sheet and abs(c.figures(m)["opening"]) >= CENTS]
    if others:
        print("  Not on the sheet, left as they are: " + ", ".join(others) + ".")
    sheet_total = sum((t for _, _, t, _ in matched), ZERO)
    system_total = sum((c.figures(m)["opening"] for m, *_ in matched), ZERO)
    print(f"\n  Sheet total K{sheet_total:,.2f}   System total for the same members K{system_total:,.2f}")
    if uncovered > 0:
        print(f"  K{uncovered:,.2f} could not be covered from payouts. Those members still differ from the sheet.")
    return uncovered == 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("workbook", help="the opening balances workbook")
    ap.add_argument("--apply", action="store_true", help="post the corrections (default: dry run)")
    ap.add_argument("--database", help="use this database name on the configured server instead of the default")
    args = ap.parse_args()

    url = make_url(settings.DATABASE_URL)
    if args.database:
        url = url.set(database=args.database)
    print(f"Database: {url.database} on {url.host}   Mode: {'APPLY' if args.apply else 'dry run'}")
    rows = read_sheet(args.workbook)
    print(f"{len(rows)} members read from the workbook")
    if args.apply and input(f"Type the database name ({url.database}) to post the corrections: ").strip() != url.database:
        sys.exit("Not confirmed. Nothing was changed.")

    with Session(create_engine(url)) as db:
        try:
            c = Close(db, Decimal("10"))
            print(f"Closed year: {c.cycle.year} (ended {c.dealing:%d %B %Y})\n")
            matched = match(c, rows)
            print()
            collect_missed_loans(c)
            set_openings(c, matched)
            if args.apply:
                db.commit()
                print("\nPosted. Run the script again without --apply to check: it should change nothing.")
            else:
                db.rollback()
                print("\nDry run: nothing was changed. Run again with --apply to post.")
        except BaseException:
            db.rollback()
            raise


if __name__ == "__main__":
    main()
