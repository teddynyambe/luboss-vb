"""Members' profit share ("interest earned"), calculated the Treasurer's way.

For every month of the financial year (December to November):

    member share = member's savings at month end
                   / all members' savings at month end
                   x interest charged on loans given out that month

* Savings at month end includes that month's own savings (bucketed by the
  journal entry's ``dealing_month``, like the rest of the reports).
* The month's pool is the full interest on loans disbursed in that month
  (accrual at origination). Loans whose disbursement was reversed are left out.
* Interest brought forward into a month is the sum of the member's shares for
  the earlier months of the same financial year.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Dict, List

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.ledger import JournalEntry, JournalLine, LedgerAccount
from app.models.transaction import Loan

FINANCIAL_YEAR_FIRST_MONTH = 12  # December; November is the last month
YEAR_CLOSE_SOURCES = ("year_close", "year_close_loan")
# Profit carried in from the previous year that the Treasurer keeps apart from
# savings. Each entry debits the member's savings and credits Group Equity, so
# the amount stops counting as savings (it earns no share) but is still owed
# to the member and is added to their profit.
PROFIT_BF_SOURCE = "profit_brought_forward"


def month_start(d: date) -> date:
    return date(d.year, d.month, 1)


def next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def financial_year_start(d: date) -> date:
    """First day of the financial year that contains ``d``."""
    if d.month >= FINANCIAL_YEAR_FIRST_MONTH:
        return date(d.year, FINANCIAL_YEAR_FIRST_MONTH, 1)
    return date(d.year - 1, FINANCIAL_YEAR_FIRST_MONTH, 1)


def _hyphenated(loan_id) -> str:
    return str(loan_id)


def monthly_interest_pool(db: Session, first: date, end_exclusive: date) -> Dict[date, Decimal]:
    """Interest on loans disbursed in each month of [first, end_exclusive)."""
    loans = (
        db.query(Loan)
        .filter(
            Loan.disbursement_date.isnot(None),
            Loan.disbursement_date >= first,
            Loan.disbursement_date < end_exclusive,
        )
        .all()
    )
    if not loans:
        return {}
    live_refs = {
        ref
        for (ref,) in db.query(JournalEntry.source_ref).filter(
            JournalEntry.source_type == "loan_disbursement",
            JournalEntry.source_ref.in_([_hyphenated(l.id) for l in loans]),
            JournalEntry.reversed_by.is_(None),
            JournalEntry.reversed_at.is_(None),
        )
    }
    pool: Dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    for loan in loans:
        if _hyphenated(loan.id) not in live_refs:
            continue
        interest = (loan.loan_amount or Decimal("0")) * (loan.percentage_interest or Decimal("0")) / Decimal("100")
        pool[month_start(loan.disbursement_date)] += interest
    return pool


def compute_profit_shares(db: Session, target_month: date) -> dict:
    """Profit share per member for each month from the start of the financial
    year up to and including ``target_month``.

    Returns ``{"months": [date, ...], "pool": {month: Decimal},
    "shares": {member_id: {month: Decimal}}, "savings": {member_id: {month: Decimal}}}``
    where savings is the month-end balance used as the weight.
    """
    target = month_start(target_month)
    first = financial_year_start(target)
    end_exclusive = next_month(target)

    months: List[date] = []
    m = first
    while m < end_exclusive:
        months.append(m)
        m = next_month(m)

    # Net savings movement per member per dealing month (everything before the
    # financial year is folded into the opening balance).
    rows = (
        db.query(
            LedgerAccount.member_id,
            JournalEntry.dealing_month,
            func.sum(JournalLine.credit_amount - JournalLine.debit_amount),
        )
        .join(JournalLine, JournalLine.ledger_account_id == LedgerAccount.id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .filter(
            LedgerAccount.member_id.isnot(None),
            LedgerAccount.account_name.ilike("%savings%"),
            JournalEntry.reversed_by.is_(None),
            JournalEntry.dealing_month < end_exclusive,
            # A year-end close posted inside this financial year must not change
            # the savings weights of that same year; closes of earlier years
            # are part of the opening balance.
            or_(
                JournalEntry.source_type.is_(None),
                JournalEntry.source_type.notin_(YEAR_CLOSE_SOURCES),
                JournalEntry.dealing_month < first,
            ),
        )
        .group_by(LedgerAccount.member_id, JournalEntry.dealing_month)
        .all()
    )
    opening: Dict[object, Decimal] = defaultdict(lambda: Decimal("0"))
    movement: Dict[object, Dict[date, Decimal]] = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
    for member_id, dealing_month, net in rows:
        net = Decimal(net or 0)
        if dealing_month < first:
            opening[member_id] += net
        else:
            movement[member_id][month_start(dealing_month)] += net

    pool = monthly_interest_pool(db, first, end_exclusive)
    member_ids = set(opening) | set(movement)
    balance = {mid: opening[mid] for mid in member_ids}
    shares: Dict[object, Dict[date, Decimal]] = {mid: {} for mid in member_ids}
    savings: Dict[object, Dict[date, Decimal]] = {mid: {} for mid in member_ids}

    for month in months:
        for mid in member_ids:
            balance[mid] += movement[mid][month]
            savings[mid][month] = balance[mid]
        total = sum(balance.values(), Decimal("0"))
        month_pool = pool.get(month, Decimal("0"))
        for mid in member_ids:
            shares[mid][month] = (balance[mid] / total * month_pool) if total > 0 else Decimal("0")

    return {
        "months": months,
        "pool": {mo: pool.get(mo, Decimal("0")) for mo in months},
        "shares": shares,
        "savings": savings,
    }


def profit_brought_forward(db: Session, on_date: date) -> Dict[object, Decimal]:
    """Per member: profit brought forward into the financial year containing
    ``on_date`` (see ``PROFIT_BF_SOURCE``)."""
    first = financial_year_start(on_date)
    end_exclusive = date(first.year + 1, first.month, 1)
    rows = (
        db.query(LedgerAccount.member_id, func.sum(JournalLine.debit_amount - JournalLine.credit_amount))
        .join(JournalLine, JournalLine.ledger_account_id == LedgerAccount.id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .filter(
            LedgerAccount.member_id.isnot(None),
            LedgerAccount.account_name.ilike("%savings%"),
            JournalEntry.source_type == PROFIT_BF_SOURCE,
            JournalEntry.reversed_by.is_(None),
            JournalEntry.dealing_month >= first,
            JournalEntry.dealing_month < end_exclusive,
        )
        .group_by(LedgerAccount.member_id)
        .all()
    )
    return {member_id: Decimal(v or 0) for member_id, v in rows}
