"""Year-end close: share out the year, keep the retention as opening balances,
and open the next financial year.

What happens to each member, in this order:

1. Their profit share for the year (see ``profit_share``) is credited to their
   savings, less the non-borrowing surcharge (a percentage of the profit, for
   members who took fewer loans than the threshold). The surcharge stays with
   the group as income.
2. The retention is set aside: a percentage of the member's savings plus
   profit, after the surcharge. It stays in savings and is the member's
   opening balance for the new year.
3. What is left pays, as far as it goes, the member's social fund due, admin
   fund due and running loans (interest first, oldest loan first).
4. Anything still left is paid out in cash.

A member whose dues are bigger than their savings and profit gets no payout;
the unpaid part of the loan stays open on the loan and is carried into the new
year, so their net opening position is negative.

Everything is posted in one database transaction: either the whole close goes
through or none of it does. Entries are tagged ``year_close`` /
``year_close_loan`` with the closing cycle's id, which is how the close is
found again for the status view and for undoing it.
"""
from __future__ import annotations

import uuid as _uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.cycle import Cycle, CyclePhase, CycleStatus
from app.models.ledger import JournalEntry, JournalLine, LedgerAccount
from app.models.member import MemberProfile, MemberStatus, MemberStatusHistory
from app.models.policy import CreditRatingInterestRange, MemberCreditRating
from app.models.transaction import Declaration, DeclarationStatus, Loan, LoanStatus, Repayment
from app.models.user import User
from app.services.accounting import create_journal_entry
from app.services.profit_share import (
    YEAR_CLOSE_SOURCES,
    compute_profit_shares,
    profit_brought_forward,
    financial_year_start,
    next_month,
)

YEAR_CLOSE = "year_close"
YEAR_CLOSE_LOAN = "year_close_loan"
CENTS = Decimal("0.01")
ZERO = Decimal("0.00")
ACTIVE_LOAN_STATUSES = [LoanStatus.OPEN, LoanStatus.DISBURSED]


def _q(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(CENTS, rounding=ROUND_HALF_UP)


def financial_year_of(cycle: Cycle) -> tuple[date, date]:
    """(first day, first day after) of the financial year a cycle covers."""
    first = financial_year_start(cycle.start_date)
    return first, date(first.year + 1, first.month, 1)


def _live(query):
    return query.filter(JournalEntry.reversed_by.is_(None), JournalEntry.reversed_at.is_(None))


def _close_entries(db: Session, cycle_id: UUID):
    return _live(
        db.query(JournalEntry).filter(
            JournalEntry.cycle_id == cycle_id,
            JournalEntry.source_type.in_(YEAR_CLOSE_SOURCES),
        )
    )


def _member_accounts(db: Session) -> Dict[UUID, Dict[str, LedgerAccount]]:
    out: Dict[UUID, Dict[str, LedgerAccount]] = defaultdict(dict)
    for acc in db.query(LedgerAccount).filter(LedgerAccount.member_id.isnot(None)).all():
        name = (acc.account_name or "").lower()
        if "savings" in name:
            key = "savings"
        elif "social fund" in name:
            key = "social"
        elif "admin fund" in name:
            key = "admin"
        else:
            continue
        out[acc.member_id].setdefault(key, acc)
    return out


def _account_totals(db: Session, account_ids, before: Optional[date] = None) -> Dict[UUID, tuple]:
    """{account_id: (debits, credits)} over live entries."""
    if not account_ids:
        return {}
    q = _live(
        db.query(
            JournalLine.ledger_account_id,
            func.coalesce(func.sum(JournalLine.debit_amount), 0),
            func.coalesce(func.sum(JournalLine.credit_amount), 0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .filter(JournalLine.ledger_account_id.in_(list(account_ids)))
    )
    if before is not None:
        q = q.filter(JournalEntry.dealing_month < before)
    return {
        acc_id: (Decimal(str(d or 0)), Decimal(str(c or 0)))
        for acc_id, d, c in q.group_by(JournalLine.ledger_account_id).all()
    }


def _running_loans(db: Session, fy_first: date, fy_end: date):
    """Per member: loans still owing (with amounts) and how many loans they
    took during the financial year. Loans with a reversed disbursement are
    ignored everywhere."""
    loans = db.query(Loan).filter(Loan.disbursement_date.isnot(None)).all()
    live_refs = {
        ref
        for (ref,) in _live(
            db.query(JournalEntry.source_ref).filter(JournalEntry.source_type == "loan_disbursement")
        )
    }
    paid = {
        loan_id: (Decimal(str(p or 0)), Decimal(str(i or 0)))
        for loan_id, p, i in _live(
            db.query(
                Repayment.loan_id,
                func.coalesce(func.sum(Repayment.principal_amount), 0),
                func.coalesce(func.sum(Repayment.interest_amount), 0),
            ).join(JournalEntry, JournalEntry.id == Repayment.journal_entry_id)
        ).group_by(Repayment.loan_id).all()
    }
    owing: Dict[UUID, list] = defaultdict(list)
    taken: Dict[UUID, int] = defaultdict(int)
    for loan in sorted(loans, key=lambda l: (l.disbursement_date, l.created_at)):
        if str(loan.id) not in live_refs:
            continue
        if fy_first <= loan.disbursement_date < fy_end:
            taken[loan.member_id] += 1
        if loan.loan_status not in ACTIVE_LOAN_STATUSES:
            continue
        amount = _q(loan.loan_amount)
        expected_interest = _q(amount * Decimal(str(loan.percentage_interest or 0)) / Decimal("100"))
        paid_p, paid_i = paid.get(loan.id, (ZERO, ZERO))
        principal = max(ZERO, amount - paid_p)
        interest = max(ZERO, expected_interest - paid_i)
        if principal + interest > 0:
            owing[loan.member_id].append({"loan": loan, "principal": principal, "interest": interest})
    return owing, taken


def build_year_end(
    db: Session,
    cycle: Cycle,
    retention_pct: Decimal = Decimal("10"),
    surcharge_pct: Decimal = Decimal("5"),
    min_loans: int = 4,
    surcharge_overrides: Optional[Dict[str, bool]] = None,
    leaving_member_ids: Optional[list] = None,
    keep_in_pct: Optional[Dict[str, object]] = None,
    keep_in_amount: Optional[Dict[str, object]] = None,
    retention_overrides: Optional[Dict[str, object]] = None,
) -> dict:
    """Work out every member's year-end figures. Reads only; posts nothing.

    The retention is ``retention_pct`` of (savings + profit - surcharge).

    ``retention_overrides`` maps a member id to the percentage of their savings
    plus profit (after the surcharge) that remains in the group, for members
    who want a different split from the standard ``retention_pct`` (for example
    90 to be paid only 10%). The rest is paid out after dues and loans.

    ``keep_in_amount`` is the same choice as ``keep_in_pct`` given as a kwacha
    amount instead of a percentage; a member has one or the other. If the
    amount is more than their payout, the whole payout is kept in.

    ``keep_in_pct`` maps a member id to the percentage (0-100) of their payout
    they want to leave in the group. That share of what is left after the
    retention, dues and loans stays in their savings as part of their opening
    balance; the rest is paid out. 100 means no cash payout at all.

    Members in ``leaving_member_ids`` are leaving the group: nothing is
    retained for them (they are paid out in full) and the close makes their
    membership inactive.
    """
    retention_pct = Decimal(str(retention_pct))
    surcharge_pct = Decimal(str(surcharge_pct))
    if not (0 <= retention_pct <= 100) or not (0 <= surcharge_pct <= 100):
        raise ValueError("Percentages must be between 0 and 100.")
    overrides = surcharge_overrides or {}
    leaving = {str(m) for m in (leaving_member_ids or [])}
    keep_in: Dict[str, Decimal] = {}
    for member_key, pct in (keep_in_pct or {}).items():
        pct = Decimal(str(pct or 0))
        if not (0 <= pct <= 100):
            raise ValueError("The share of a payout kept in the group must be between 0 and 100 percent.")
        if pct > 0:
            keep_in[str(member_key)] = pct
    own_retention: Dict[str, Decimal] = {}
    for member_key, pct in (retention_overrides or {}).items():
        pct = Decimal(str(pct if pct is not None else 0))
        if not (0 <= pct <= 100):
            raise ValueError("The share that remains in the group must be between 0 and 100 percent.")
        own_retention[str(member_key)] = pct
    keep_amounts: Dict[str, Decimal] = {}
    for member_key, amount in (keep_in_amount or {}).items():
        amount = _q(amount)
        if amount < 0:
            raise ValueError("The amount of a payout kept in the group cannot be negative.")
        if amount > 0:
            keep_amounts[str(member_key)] = amount
    if set(keep_in) & set(keep_amounts):
        raise ValueError("Give either a percentage or an amount to keep in for a member, not both.")
    if leaving & (set(keep_in) | set(keep_amounts)):
        raise ValueError("A member who is leaving the group cannot keep part of their payout in as an opening balance.")

    fy_first, fy_end = financial_year_of(cycle)
    last_month = date(fy_end.year, fy_end.month, 1) - timedelta(days=1)
    last_month = date(last_month.year, last_month.month, 1)

    profit = compute_profit_shares(db, last_month)
    brought_forward = profit_brought_forward(db, last_month)
    accounts = _member_accounts(db)
    savings_ids = [a["savings"].id for a in accounts.values() if "savings" in a]
    due_ids = [a[k].id for a in accounts.values() for k in ("social", "admin") if k in a]
    savings_totals = _account_totals(db, savings_ids, before=fy_end)
    due_totals = _account_totals(db, due_ids)
    owing, taken = _running_loans(db, fy_first, fy_end)

    names = {
        m.id: (f"{(u.last_name or '').strip().title()} {(u.first_name or '').strip().title()}".strip(), m.status)
        for m, u in db.query(MemberProfile, User).join(User, MemberProfile.user_id == User.id).all()
    }

    rows = []
    for member_id, (name, status) in names.items():
        accs = accounts.get(member_id, {})
        savings = ZERO
        if "savings" in accs:
            d, c = savings_totals.get(accs["savings"].id, (ZERO, ZERO))
            savings = _q(c - d)
        # A member whose savings are negative in the books would get a negative
        # share; nobody is charged a loss, so that counts as no profit.
        profit_year = max(ZERO, _q(sum(profit["shares"].get(member_id, {}).values(), Decimal("0"))))
        profit_bf = max(ZERO, _q(brought_forward.get(member_id, 0)))
        profit_share = profit_year + profit_bf

        def _due(key):
            if key not in accs:
                return ZERO
            d, c = due_totals.get(accs[key].id, (ZERO, ZERO))
            return max(ZERO, _q(d - c))

        social_due, admin_due = _due("social"), _due("admin")
        loans = owing.get(member_id, [])
        loan_due = sum((l["principal"] + l["interest"] for l in loans), ZERO)
        loans_taken = taken.get(member_id, 0)

        if savings == 0 and profit_share == 0 and loan_due == 0 and social_due == 0 and admin_due == 0:
            continue

        below_threshold = loans_taken < min_loans
        surcharged = overrides.get(str(member_id), below_threshold)
        positive_profit = max(ZERO, profit_share)
        surcharge = _q(positive_profit * surcharge_pct / 100) if surcharged else ZERO
        is_leaving = str(member_id) in leaving
        member_retention_pct = ZERO if is_leaving else own_retention.get(str(member_id), retention_pct)
        net_profit = profit_share - surcharge
        # Retention: a share of everything the member has in the group, that is
        # savings plus profit, once the surcharge has come off.
        retention = _q(max(ZERO, savings + net_profit) * member_retention_pct / 100)

        # What can be used for dues and payout once the retention is set aside.
        available = max(ZERO, savings + net_profit - retention)
        social_paid = min(social_due, available); available -= social_paid
        admin_paid = min(admin_due, available); available -= admin_paid
        loan_payments = []
        for l in loans:
            pay_i = min(l["interest"], available); available -= pay_i
            pay_p = min(l["principal"], available); available -= pay_p
            loan_payments.append({
                "loan_id": str(l["loan"].id),
                "principal_owed": l["principal"], "interest_owed": l["interest"],
                "principal_paid": pay_p, "interest_paid": pay_i,
                "clears_loan": pay_p == l["principal"] and pay_i == l["interest"],
            })
        loan_paid = sum((p["principal_paid"] + p["interest_paid"] for p in loan_payments), ZERO)
        keep_pct = keep_in.get(str(member_id), ZERO)
        keep_amount = keep_amounts.get(str(member_id), ZERO)
        kept_in = min(keep_amount, available) if keep_amount > 0 else _q(available * keep_pct / 100)
        payout = available - kept_in
        opening_savings = savings + net_profit - social_paid - admin_paid - loan_paid - payout
        still_owed = (social_due - social_paid) + (admin_due - admin_paid) + (loan_due - loan_paid)

        rows.append({
            "member_id": str(member_id),
            "name": name,
            "status": status.value if hasattr(status, "value") else str(status),
            "savings": savings,
            "profit": profit_share,
            "profit_brought_forward": profit_bf,
            "leaving": is_leaving,
            "keep_pct": keep_pct,
            "keep_amount": keep_amount,
            "kept_in": kept_in,
            "loans_taken": loans_taken,
            "below_threshold": below_threshold,
            "surcharged": bool(surcharged),
            "surcharge": surcharge,
            "retention": retention,
            "retention_pct": member_retention_pct,
            "retention_overridden": (not is_leaving) and str(member_id) in own_retention,
            "social_due": social_due, "social_paid": social_paid,
            "admin_due": admin_due, "admin_paid": admin_paid,
            "loan_due": loan_due, "loan_paid": loan_paid,
            "loan_payments": loan_payments,
            "payout": payout,
            "opening_savings": opening_savings,
            "still_owed": still_owed,
            "net_opening_position": opening_savings - still_owed,
        })
    rows.sort(key=lambda r: r["name"].lower())

    total_keys = ["kept_in", "savings", "profit", "surcharge", "retention", "social_due", "social_paid",
                  "admin_due", "admin_paid", "loan_due", "loan_paid", "payout",
                  "opening_savings", "still_owed", "net_opening_position"]
    totals = {k: sum((r[k] for r in rows), ZERO) for k in total_keys}

    bank = db.query(LedgerAccount).filter(LedgerAccount.account_code == "BANK_CASH").first()
    bank_balance = None
    if bank:
        d, c = _account_totals(db, [bank.id]).get(bank.id, (ZERO, ZERO))
        bank_balance = _q(d - c)

    warnings = []
    today = date.today()
    if today < fy_end:
        warnings.append(
            f"The financial year runs to {(fy_end - timedelta(days=1)).strftime('%d %B %Y')}. "
            "It cannot be closed before it has ended."
        )
    pending = db.query(func.count(Declaration.id)).filter(
        Declaration.effective_month >= fy_first,
        Declaration.effective_month < fy_end,
        Declaration.status.in_([DeclarationStatus.PENDING, DeclarationStatus.PROOF]),
    ).scalar() or 0
    if pending:
        warnings.append(
            f"{pending} declaration(s) for this year are not yet approved. "
            "Anything not approved before closing is left out of the savings and profit figures."
        )
    if bank_balance is not None and totals["payout"] > bank_balance:
        warnings.append(
            f"Total cash payout (K{totals['payout']:,.2f}) is more than the Bank / Cash balance "
            f"in the books (K{bank_balance:,.2f})."
        )
    short = [r["name"] for r in rows if r["keep_amount"] > r["kept_in"]]
    if short:
        warnings.append(
            "Asked to keep in more than their payout, so their whole payout is kept in: " + ", ".join(short) + "."
        )
    leaving_owing = [r["name"] for r in rows if r["leaving"] and r["still_owed"] > 0]
    if leaving_owing:
        warnings.append("Leaving members who still owe the group after the share-out: " + ", ".join(leaving_owing) + ".")
    negative = [r["name"] for r in rows if r["savings"] < 0]
    if negative:
        warnings.append("Members with negative savings in the books: " + ", ".join(negative) + ".")

    next_year = _next_year_label(cycle, fy_end)
    return {
        "cycle": {"id": str(cycle.id), "year": cycle.year, "status": cycle.status.value},
        "financial_year": {"first_month": fy_first.isoformat(), "last_month": last_month.isoformat()},
        "new_year": {
            "year": next_year,
            "start_date": fy_end.isoformat(),
            "end_date": (date(fy_end.year + 1, fy_end.month, 1) - timedelta(days=1)).isoformat(),
        },
        "params": {"retention_pct": retention_pct, "surcharge_pct": surcharge_pct, "min_loans": min_loans},
        "profit_pool": sum(profit["pool"].values(), Decimal("0")),
        "leaving_member_ids": sorted(leaving),
        "keep_in_pct": dict(sorted(keep_in.items())),
        "keep_in_amount": dict(sorted(keep_amounts.items())),
        "retention_overrides": dict(sorted(own_retention.items())),
        "bank_balance": bank_balance,
        "members": rows,
        "totals": totals,
        "warnings": warnings,
        "can_close": cycle.status == CycleStatus.ACTIVE and today >= fy_end,
    }


def _next_year_label(cycle: Cycle, fy_end: date) -> str:
    try:
        return str(int(cycle.year) + 1)
    except (TypeError, ValueError):
        return str(fy_end.year + 1)


def _org_account(db: Session, code: str) -> LedgerAccount:
    acc = db.query(LedgerAccount).filter(LedgerAccount.account_code == code).first()
    if not acc:
        raise ValueError(f"Ledger account {code} is missing.")
    return acc


def close_year(
    db: Session,
    cycle_id: UUID,
    user_id: UUID,
    reason: str,
    retention_pct: Decimal = Decimal("10"),
    surcharge_pct: Decimal = Decimal("5"),
    min_loans: int = 4,
    surcharge_overrides: Optional[Dict[str, bool]] = None,
    expected_total_payout: Optional[Decimal] = None,
    leaving_member_ids: Optional[list] = None,
    keep_in_pct: Optional[Dict[str, object]] = None,
    keep_in_amount: Optional[Dict[str, object]] = None,
    retention_overrides: Optional[Dict[str, object]] = None,
) -> dict:
    """Post the year-end close and open the next financial year. One transaction."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("Please give a reason or note for the close (at least 5 characters).")
    cycle = db.query(Cycle).filter(Cycle.id == cycle_id).with_for_update().first()
    if not cycle:
        raise ValueError("Cycle not found.")
    if cycle.status != CycleStatus.ACTIVE:
        raise ValueError("Only the active year can be closed.")
    if _close_entries(db, cycle.id).first():
        raise ValueError("This year has already been closed.")
    fy_first, fy_end = financial_year_of(cycle)
    if date.today() < fy_end:
        raise ValueError("The financial year has not ended yet.")

    plan = build_year_end(db, cycle, retention_pct, surcharge_pct, min_loans, surcharge_overrides, leaving_member_ids, keep_in_pct, keep_in_amount, retention_overrides)
    if expected_total_payout is not None and _q(expected_total_payout) != _q(plan["totals"]["payout"]):
        raise ValueError(
            "The figures have changed since the preview was loaded. Refresh the preview and check it again."
        )

    try:
        accounts = _member_accounts(db)
        interest_income = _org_account(db, "INTEREST_INCOME")
        equity = _org_account(db, "EQUITY")
        bank = _org_account(db, "BANK_CASH")
        loans_rec = db.query(LedgerAccount).filter(
            LedgerAccount.account_code.like("LOANS_RECEIVABLE%"), LedgerAccount.member_id.is_(None)
        ).first() or _org_account(db, "LOANS_RECEIVABLE")
        interest_rec = db.query(LedgerAccount).filter(
            LedgerAccount.account_code == "INTEREST_RECEIVABLE"
        ).first() or interest_income
        dealing = fy_end - timedelta(days=1)   # last day of the closing year
        label = cycle.year

        for row in plan["members"]:
            member_id = UUID(row["member_id"])
            accs = accounts.get(member_id, {})
            savings_acc = accs.get("savings")
            lines = []

            def move(debit_acc, credit_acc, amount, text):
                if amount <= 0:
                    return
                lines.append({"account_id": debit_acc.id, "debit_amount": amount, "credit_amount": ZERO, "description": text})
                lines.append({"account_id": credit_acc.id, "debit_amount": ZERO, "credit_amount": amount, "description": text})

            net_profit = row["profit"] - row["surcharge"]
            needs_savings = net_profit > 0 or row["social_paid"] > 0 or row["admin_paid"] > 0 \
                or row["loan_paid"] > 0 or row["payout"] > 0
            if needs_savings and not savings_acc:
                raise ValueError(f"{row['name']} has no savings account.")
            if net_profit > 0:
                text = f"Year {label} profit share K{row['profit']:,.2f}"
                if row["surcharge"] > 0:
                    text += f" less non-borrowing surcharge K{row['surcharge']:,.2f}"
                # This year's share comes out of interest income; profit carried
                # in from last year was parked in Group Equity.
                from_income = min(net_profit, max(ZERO, row["profit"] - row["profit_brought_forward"]))
                move(interest_income, savings_acc, from_income, text)
                move(equity, savings_acc, net_profit - from_income, f"Year {label} profit brought forward from last year")
            if row["social_paid"] > 0:
                move(savings_acc, accs["social"], row["social_paid"], f"Year {label} close: social fund due paid from savings")
            if row["admin_paid"] > 0:
                move(savings_acc, accs["admin"], row["admin_paid"], f"Year {label} close: admin fund due paid from savings")
            if row["payout"] > 0:
                move(savings_acc, bank, row["payout"], f"Year {label} payout")
            if lines:
                create_journal_entry(
                    db=db,
                    description=(
                        f"Year {label} close — {row['name']}: payout K{row['payout']:,.2f}, "
                        f"opening balance K{row['opening_savings']:,.2f}"
                    )[:255],
                    lines=lines, dealing_month=dealing, cycle_id=cycle.id,
                    source_type=YEAR_CLOSE, source_ref=f"{cycle.id}:{member_id}"[:100],
                    created_by=user_id, commit=False,
                )

            for pay in row["loan_payments"]:
                total = pay["principal_paid"] + pay["interest_paid"]
                if total <= 0:
                    continue
                loan = db.query(Loan).filter(Loan.id == UUID(pay["loan_id"])).first()
                loan_lines = [{
                    "account_id": savings_acc.id, "debit_amount": total, "credit_amount": ZERO,
                    "description": f"Year {label} close: loan paid from savings (principal K{pay['principal_paid']:,.2f}, interest K{pay['interest_paid']:,.2f})",
                }]
                if pay["principal_paid"] > 0:
                    loan_lines.append({"account_id": loans_rec.id, "debit_amount": ZERO, "credit_amount": pay["principal_paid"],
                                       "description": "Loan principal repayment (year-end close)"})
                if pay["interest_paid"] > 0:
                    loan_lines.append({"account_id": interest_rec.id, "debit_amount": ZERO, "credit_amount": pay["interest_paid"],
                                       "description": "Interest collected (year-end close)"})
                rep_id = _uuid.uuid4()
                # The loan's status before the close is kept in the description
                # so an undo can put it back exactly.
                je = create_journal_entry(
                    db=db,
                    description=f"Year {label} close — {row['name']}: loan {str(loan.id)[:8]} paid K{total:,.2f} from savings [was:{loan.loan_status.value}]"[:255],
                    lines=loan_lines, dealing_month=dealing, cycle_id=cycle.id,
                    source_type=YEAR_CLOSE_LOAN, source_ref=str(rep_id),
                    created_by=user_id, commit=False,
                )
                db.add(Repayment(
                    id=rep_id, loan_id=loan.id, repayment_date=dealing,
                    principal_amount=pay["principal_paid"], interest_amount=pay["interest_paid"],
                    total_amount=total, journal_entry_id=je.id,
                ))
                if pay["clears_loan"]:
                    loan.loan_status = LoanStatus.CLOSED

        # Members leaving the group: paid out above, now made inactive. The
        # history row's reason is how an undo finds them again.
        left = 0
        for row in plan["members"]:
            if not row["leaving"]:
                continue
            member = db.query(MemberProfile).filter(MemberProfile.id == UUID(row["member_id"])).first()
            if member and member.status == MemberStatus.ACTIVE:
                member.status = MemberStatus.INACTIVE
                # Same as suspending a member: the login is unapproved too.
                account = db.query(User).filter(User.id == member.user_id).first()
                if account:
                    account.approved = False
                db.add(MemberStatusHistory(
                    member_profile_id=member.id, old_status=MemberStatus.ACTIVE,
                    new_status=MemberStatus.INACTIVE, changed_by=user_id,
                    reason=_leaving_reason(cycle),
                ))
                left += 1

        new_cycle = _open_next_cycle(db, cycle, fy_end, user_id)
        for phase in db.query(CyclePhase).filter(CyclePhase.cycle_id == cycle.id).all():
            phase.is_open = False
        cycle.status = CycleStatus.CLOSED
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "closed_year": cycle.year,
        "new_year": new_cycle.year,
        "new_cycle_id": str(new_cycle.id),
        "members": len(plan["members"]),
        "members_left": left,
        "totals": plan["totals"],
        "plan": plan,
        "reason": reason,
    }


def _leaving_reason(cycle: Cycle) -> str:
    return f"Left the group at the year-end close of {cycle.year} [year_close:{cycle.id}]"


def _open_next_cycle(db: Session, cycle: Cycle, fy_end: date, user_id: UUID) -> Cycle:
    """Create (or reuse a prepared draft of) the next year's cycle with the
    same settings as the closing one, and make it the active cycle."""
    year = _next_year_label(cycle, fy_end)
    new_cycle = db.query(Cycle).filter(Cycle.year == year).first()
    if new_cycle and new_cycle.status == CycleStatus.CLOSED:
        raise ValueError(f"A closed cycle for {year} already exists.")
    if not new_cycle:
        new_cycle = Cycle(
            year=year,
            start_date=fy_end,
            end_date=date(fy_end.year + 1, fy_end.month, 1) - timedelta(days=1),
            status=CycleStatus.DRAFT,
            social_fund_required=cycle.social_fund_required,
            admin_fund_required=cycle.admin_fund_required,
            created_by=user_id,
        )
        db.add(new_cycle)
        db.flush()
        for ph in db.query(CyclePhase).filter(CyclePhase.cycle_id == cycle.id).all():
            db.add(CyclePhase(
                cycle_id=new_cycle.id, phase_type=ph.phase_type, phase_order=ph.phase_order,
                is_open=ph.is_open, monthly_start_day=ph.monthly_start_day,
                monthly_end_day=ph.monthly_end_day, penalty_amount=ph.penalty_amount,
                penalty_type_id=ph.penalty_type_id, auto_apply_penalty=ph.auto_apply_penalty,
            ))
        for r in db.query(CreditRatingInterestRange).filter(CreditRatingInterestRange.cycle_id == cycle.id).all():
            db.add(CreditRatingInterestRange(
                tier_id=r.tier_id, cycle_id=new_cycle.id, term_months=r.term_months,
                effective_rate_percent=r.effective_rate_percent,
            ))
        inactive_ids = {
            m_id for (m_id,) in db.query(MemberProfile.id).filter(MemberProfile.status != MemberStatus.ACTIVE)
        }
        for r in db.query(MemberCreditRating).filter(MemberCreditRating.cycle_id == cycle.id).all():
            if r.member_id in inactive_ids:
                continue
            db.add(MemberCreditRating(
                member_id=r.member_id, cycle_id=new_cycle.id, tier_id=r.tier_id,
                scheme_id=r.scheme_id, assigned_by=user_id,
                notes=f"Carried over from {cycle.year} at year-end close",
            ))
    db.query(Cycle).filter(
        Cycle.id.notin_([cycle.id, new_cycle.id]), Cycle.status == CycleStatus.ACTIVE
    ).update({Cycle.status: CycleStatus.DRAFT}, synchronize_session=False)
    new_cycle.status = CycleStatus.ACTIVE
    return new_cycle


def year_end_status(db: Session) -> dict:
    """The most recent year that was closed through this feature, if any."""
    je = _live(
        db.query(JournalEntry).filter(JournalEntry.source_type == YEAR_CLOSE)
    ).order_by(JournalEntry.entry_date.desc()).first()
    if not je:
        return {"closed": None}
    cycle = db.query(Cycle).filter(Cycle.id == je.cycle_id).first()
    entries = _close_entries(db, je.cycle_id).all()
    bank = db.query(LedgerAccount).filter(LedgerAccount.account_code == "BANK_CASH").first()
    payout = ZERO
    if bank and entries:
        # Net of any later correction that moved part of a payout back to savings.
        payout = Decimal(str(
            db.query(func.coalesce(func.sum(JournalLine.credit_amount - JournalLine.debit_amount), 0)).filter(
                JournalLine.journal_entry_id.in_([e.id for e in entries]),
                JournalLine.ledger_account_id == bank.id,
            ).scalar() or 0
        ))
    return {
        "closed": {
            "cycle_id": str(je.cycle_id),
            "year": cycle.year if cycle else None,
            "closed_at": je.entry_date.isoformat() if je.entry_date else None,
            "entries": len(entries),
            "members": len({e.source_ref for e in entries if e.source_type == YEAR_CLOSE}),
            "total_payout": payout,
        }
    }


def undo_year_close(db: Session, cycle_id: UUID, user_id: UUID, reason: str) -> dict:
    """Take back a year-end close: its entries are marked reversed, loans it
    closed are reopened, the closed year becomes active again and the new
    year's cycle goes back to draft. Refused once the new year has activity."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("Please give a reason for undoing the close (at least 5 characters).")
    cycle = db.query(Cycle).filter(Cycle.id == cycle_id).with_for_update().first()
    if not cycle:
        raise ValueError("Cycle not found.")
    entries = _close_entries(db, cycle.id).all()
    if not entries:
        raise ValueError("There is no year-end close to undo for this year.")

    _, fy_end = financial_year_of(cycle)
    new_cycle = db.query(Cycle).filter(Cycle.year == _next_year_label(cycle, fy_end)).first()
    if new_cycle:
        used = (
            db.query(func.count(JournalEntry.id)).filter(JournalEntry.cycle_id == new_cycle.id).scalar()
            + db.query(func.count(Declaration.id)).filter(Declaration.cycle_id == new_cycle.id).scalar()
            + db.query(func.count(Loan.id)).filter(Loan.cycle_id == new_cycle.id).scalar()
        )
        if used:
            raise ValueError(
                f"The {new_cycle.year} year already has declarations, loans or postings, "
                "so the close can no longer be undone automatically."
            )

    try:
        now = datetime.now()
        reopened = 0
        for je in entries:
            if je.source_type == YEAR_CLOSE_LOAN:
                rep = db.query(Repayment).filter(Repayment.journal_entry_id == je.id).first()
                loan = db.query(Loan).filter(Loan.id == rep.loan_id).first() if rep else None
                if loan and loan.loan_status == LoanStatus.CLOSED and "[was:" in (je.description or ""):
                    was = je.description.split("[was:")[-1].split("]")[0]
                    try:
                        loan.loan_status = LoanStatus(was)
                        reopened += 1
                    except ValueError:
                        loan.loan_status = LoanStatus.OPEN
                        reopened += 1
            je.reversed_by = user_id
            je.reversed_at = now

        rejoined = 0
        for hist in db.query(MemberStatusHistory).filter(MemberStatusHistory.reason == _leaving_reason(cycle)).all():
            member = db.query(MemberProfile).filter(MemberProfile.id == hist.member_profile_id).first()
            if member and member.status == MemberStatus.INACTIVE:
                member.status = MemberStatus.ACTIVE
                account = db.query(User).filter(User.id == member.user_id).first()
                if account:
                    account.approved = True
                db.add(MemberStatusHistory(
                    member_profile_id=member.id, old_status=MemberStatus.INACTIVE,
                    new_status=MemberStatus.ACTIVE, changed_by=user_id,
                    reason=f"Year-end close of {cycle.year} undone",
                ))
                rejoined += 1

        if new_cycle:
            new_phases = {p.phase_type: p for p in db.query(CyclePhase).filter(CyclePhase.cycle_id == new_cycle.id).all()}
            for ph in db.query(CyclePhase).filter(CyclePhase.cycle_id == cycle.id).all():
                if ph.phase_type in new_phases:
                    ph.is_open = new_phases[ph.phase_type].is_open
            new_cycle.status = CycleStatus.DRAFT
        cycle.status = CycleStatus.ACTIVE
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "year": cycle.year,
        "entries_reversed": len(entries),
        "loans_reopened": reopened,
        "members_reactivated": rejoined,
        "new_cycle_set_to_draft": new_cycle.year if new_cycle else None,
        "reason": reason,
    }


def year_end_report_columns(db: Session, month: date) -> Optional[dict]:
    """Payout and opening balance per member, for the group report of the last
    month of a financial year. ``None`` for any other month.

    After the year has been closed these are the posted figures. Before that
    they are a projection with the standard settings (the Chairman's choices
    on the Year-End page — leavers, members keeping their money in, surcharge
    changes — only take effect when the year is closed).
    """
    fy_first = financial_year_start(month)
    fy_end = date(fy_first.year + 1, fy_first.month, 1)
    if next_month(date(month.year, month.month, 1)) != fy_end:
        return None
    cycle = next(
        (c for c in db.query(Cycle).all() if financial_year_of(c) == (fy_first, fy_end)), None
    )
    if not cycle:
        return None

    entries = _close_entries(db, cycle.id).filter(JournalEntry.source_type == YEAR_CLOSE).all()
    if entries:
        bank = _org_account(db, "BANK_CASH")
        paid = dict(
            db.query(JournalLine.journal_entry_id, func.sum(JournalLine.credit_amount - JournalLine.debit_amount))
            .filter(JournalLine.journal_entry_id.in_([e.id for e in entries]),
                    JournalLine.ledger_account_id == bank.id)
            .group_by(JournalLine.journal_entry_id).all()
        )
        accounts = _member_accounts(db)
        totals = _account_totals(db, [a["savings"].id for a in accounts.values() if "savings" in a], before=fy_end)
        by_member = {}
        for member_id, accs in accounts.items():
            if "savings" not in accs:
                continue
            d, c = totals.get(accs["savings"].id, (ZERO, ZERO))
            by_member[str(member_id)] = {"payout": ZERO, "opening_balance": _q(c - d)}
        for e in entries:
            member_id = (e.source_ref or "").split(":")[-1]
            if member_id in by_member:
                by_member[member_id]["payout"] += _q(paid.get(e.id, 0))
        return {"status": "final", "year": cycle.year, "by_member": by_member}

    if cycle.status != CycleStatus.ACTIVE:
        return None
    plan = build_year_end(db, cycle)
    return {
        "status": "projected",
        "year": cycle.year,
        "by_member": {
            r["member_id"]: {"payout": r["payout"], "opening_balance": r["opening_savings"]}
            for r in plan["members"]
        },
    }
