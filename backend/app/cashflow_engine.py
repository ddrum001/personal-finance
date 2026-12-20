"""Cashflow projection engine.

Builds the day-by-day projection for the checking account from three sources:

  * scheduled entries   (CashflowEntry; one-time or recurring)        source_key "entry:<id>"
  * card payments       (generated from each card's autopay settings)  source_key "card:<account_id>"
  * promo payoffs       (PromoBalance lump sums before the 0% ends)   source_key "promo:<id>"

Every occurrence moves through forecast → confirmed → posted:

  * forecast   an estimate (variable bill, future card statement)
  * confirmed  the real amount is known (fixed bill, current card statement, or confirmed by hand)
  * posted     matched to a real checking transaction; it is already in the balance,
               so it is dropped from the projection

Per-occurrence changes (skip one, change one amount/date, confirm, mark paid) are stored as
CashflowOverride rows keyed by (source_key, originally scheduled date).
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import mean
from typing import Optional

from sqlalchemy.orm import Session

from .models import (
    Account, AppSetting, CashflowEntry, CashflowOverride, PlaidItem, PromoBalance, Transaction,
)

LOOKBACK_DAYS = 14          # how far back to look for scheduled items that may not have posted yet
MATCH_EARLY_DAYS = 5        # a transaction may post this many days before its scheduled date
MATCH_LATE_DAYS = 7         # …or this many days after
CARD_SPEND_MONTHS = 3       # months of card spending used to forecast future statement balances
DEFAULT_PROMO_LEAD_DAYS = 14
STALE_SYNC_DAYS = 3         # bank connection hasn't synced in this long → probably needs reconnecting
STALE_STATEMENT_DAYS = 35   # card statement info older than this → refresh liabilities

RECURRENCES = ("weekly", "biweekly", "semimonthly", "monthly", "bimonthly", "quarterly", "yearly")


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------

def add_months(d: date, months: int, day: Optional[int] = None) -> date:
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    target_day = day if day is not None else d.day
    return date(year, month, min(target_day, calendar.monthrange(year, month)[1]))


def adjust_for_weekend(d: date, rule: Optional[str]) -> date:
    if rule not in ("before", "after"):
        return d
    step = -1 if rule == "before" else 1
    while d.weekday() >= 5:
        d += timedelta(days=step)
    return d


def recurrence_dates(entry: CashflowEntry, start: date, end: date) -> list[date]:
    """Scheduled (unadjusted) dates of an entry within [start, end]."""
    first = entry.date
    if not entry.is_recurring or not entry.recurrence:
        return [first] if start <= first <= end else []

    stop = min(end, entry.recurrence_end_date) if entry.recurrence_end_date else end
    out: list[date] = []

    if entry.recurrence in ("weekly", "biweekly"):
        step = timedelta(weeks=1 if entry.recurrence == "weekly" else 2)
        d = first
        if d < start:
            d += step * ((start - d).days // step.days)
        while d <= stop:
            if d >= start:
                out.append(d)
            d += step
        return out

    if entry.recurrence == "semimonthly":
        days = sorted({first.day, entry.second_day or (15 if first.day != 15 else 1)})
        k = 0
        while True:
            month_start = add_months(first.replace(day=1), k)
            if month_start > stop:
                break
            for day in days:
                d = add_months(month_start, 0, day)
                if first <= d <= stop and d >= start:
                    out.append(d)
            k += 1
        return out

    months = {"monthly": 1, "bimonthly": 2, "quarterly": 3, "yearly": 12}.get(entry.recurrence)
    if months is None:
        return [first] if start <= first <= end else []
    k = 0
    while True:
        d = add_months(first, k * months, first.day)
        if d > stop:
            break
        if d >= start:
            out.append(d)
        k += 1
    return out


# ---------------------------------------------------------------------------
# Occurrences
# ---------------------------------------------------------------------------

@dataclass
class Occurrence:
    source_key: str
    source_type: str              # entry | card | promo
    source_id: str
    name: str
    scheduled_date: date          # original date — the override key
    date: date                    # effective date (after weekend shift / override)
    amount: float                 # positive = money in, negative = money out
    status: str                   # forecast | confirmed | posted | skipped
    notes: Optional[str] = None
    recurrence: Optional[str] = None
    match_text: Optional[str] = None
    is_estimate: bool = False
    overridden: bool = False
    overdue: bool = False
    posted_transaction: Optional[dict] = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "key": f"{self.source_key}|{self.scheduled_date.isoformat()}",
            "source_key": self.source_key,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "name": self.name,
            "scheduled_date": self.scheduled_date,
            "date": self.date,
            "amount": round(self.amount, 2),
            "status": self.status,
            "notes": self.notes,
            "recurrence": self.recurrence,
            "is_estimate": self.is_estimate,
            "overridden": self.overridden,
            "overdue": self.overdue,
            "posted_transaction": self.posted_transaction,
            **self.extra,
        }


def _txn_text(t: Transaction) -> str:
    return " ".join(filter(None, [t.name, t.merchant_name, t.original_description])).lower()


def _checking_accounts(db: Session) -> list[Account]:
    return [
        a for a in db.query(Account).filter(Account.is_excluded == False).all()
        if a.subtype == "checking"
    ]


def _estimate_from_history(txns: list[Transaction], match_text: str, sign: int) -> Optional[float]:
    """Average of the last 3 checking transactions whose text contains match_text."""
    needle = match_text.lower()
    hits = sorted(
        (t for t in txns if needle in _txn_text(t) and (-t.amount) * sign > 0),
        key=lambda t: t.date,
    )[-3:]
    if not hits:
        return None
    return round(mean(-t.amount for t in hits), 2)


def _card_monthly_spend(db: Session, account_id: str, today: date) -> Optional[float]:
    """Average charges per month on a card over the last few full months (payments excluded)."""
    first_of_this_month = today.replace(day=1)
    since = add_months(first_of_this_month, -CARD_SPEND_MONTHS)
    charges = (
        db.query(Transaction)
        .filter(
            Transaction.account_id == account_id,
            Transaction.date >= since,
            Transaction.date < first_of_this_month,
            Transaction.amount > 0,
        )
        .all()
    )
    if not charges:
        return None
    return round(sum(t.amount for t in charges) / CARD_SPEND_MONTHS, 2)


def _card_paid_off_date(db: Session, acct: Account) -> Optional[date]:
    """If a promo payoff from checking clears (nearly) the whole card balance, the date it happens.
    Forecast card payments after that date are dropped — there's nothing left to pay."""
    if not acct.balance or acct.balance <= 0:
        return None
    best = None
    for p in db.query(PromoBalance).filter(PromoBalance.account_id == acct.account_id).all():
        if (p.payoff_plan or "checking") != "checking":
            continue
        amount = acct.balance if p.promo_type == "purchases" else p.current_amount
        if amount and amount >= acct.balance * 0.95:
            d = p.payoff_date or (p.promo_end_date - timedelta(days=DEFAULT_PROMO_LEAD_DAYS))
            best = d if best is None or d < best else best
    return best


def _card_occurrences(db: Session, acct: Account, today: date, start: date, end: date) -> list[Occurrence]:
    if not acct.autopay_type:
        return []
    paid_off = _card_paid_off_date(db, acct)
    timing = acct.autopay_timing or "on_due_date"
    due = acct.statement_due_date
    if timing in ("on_due_date", "days_before_due") and not due:
        return []

    def pay_date_for_cycle(k: int) -> date:
        if timing == "day_of_month":
            dom = max(1, min(acct.autopay_timing_value or 1, 28))
            anchor = today if today.day <= dom else add_months(today, 1)
            return add_months(anchor, k, dom)
        cycle_due = add_months(due, k)
        if timing == "days_before_due":
            return cycle_due - timedelta(days=acct.autopay_timing_value or 0)
        return cycle_due

    name = f"{acct.nickname or acct.name} payment"
    forecast_spend = None
    out: list[Occurrence] = []
    for k in range(0, 15):
        pay = pay_date_for_cycle(k)
        if pay > end:
            break
        if pay < start:
            continue

        status = "confirmed"
        if acct.autopay_type == "fixed":
            amt = acct.autopay_fixed_amount
            label = "fixed amount"
        elif acct.autopay_type == "minimum":
            amt = acct.minimum_payment
            label = "minimum payment"
            if k > 0:
                status = "forecast"
        else:  # statement | full
            label = "statement balance" if acct.autopay_type == "statement" else "full balance"
            if k == 0:
                amt = acct.statement_balance if acct.autopay_type == "statement" else acct.balance
            else:
                if forecast_spend is None:
                    forecast_spend = _card_monthly_spend(db, acct.account_id, today) or 0.0
                amt = forecast_spend
                status = "forecast"
                label = "est. from avg. monthly spend"

        if not amt or amt <= 0:
            continue
        if paid_off and pay > paid_off and status == "forecast":
            continue
        out.append(Occurrence(
            source_key=f"card:{acct.account_id}",
            source_type="card",
            source_id=acct.account_id,
            name=name,
            scheduled_date=pay,
            date=pay,
            amount=-abs(amt),
            status=status,
            notes=f"Autopay · {label}",
            is_estimate=status == "forecast",
        ))
    return out


def _promo_occurrences(db: Session, promo: PromoBalance, start: date, end: date) -> list[Occurrence]:
    plan = promo.payoff_plan or "checking"
    if plan == "none":
        return []
    acct = db.get(Account, promo.account_id)
    card = (acct.nickname or acct.name) if acct else "Card"
    amount = (acct.balance if (acct and promo.promo_type == "purchases" and acct.balance is not None)
              else promo.current_amount)
    if not amount or amount <= 0:
        return []
    pay = promo.payoff_date or (promo.promo_end_date - timedelta(days=DEFAULT_PROMO_LEAD_DAYS))
    if not (start <= pay <= end):
        return []
    rollover = plan == "rollover"
    return [Occurrence(
        source_key=f"promo:{promo.id}",
        source_type="promo",
        source_id=str(promo.id),
        name=f"{card} — promo payoff ({promo.description})",
        scheduled_date=pay,
        date=pay,
        amount=0.0 if rollover else -abs(amount),
        status="confirmed",
        notes=(f"Rolling over ${amount:,.0f} to another promo" if rollover
               else f"0% ends {promo.promo_end_date.isoformat()}"),
        extra={
            "promo_end_date": promo.promo_end_date,
            "promo_amount": round(amount, 2),
            "payoff_plan": plan,
        },
    )]


def _entry_occurrences(entry: CashflowEntry, start: date, end: date, checking_txns: list[Transaction]) -> list[Occurrence]:
    amount = entry.amount
    if entry.is_estimate and entry.match_text:
        est = _estimate_from_history(checking_txns, entry.match_text, 1 if entry.amount >= 0 else -1)
        if est is not None:
            amount = est
    out = []
    for d in recurrence_dates(entry, start, end):
        out.append(Occurrence(
            source_key=f"entry:{entry.id}",
            source_type="entry",
            source_id=str(entry.id),
            name=entry.name,
            scheduled_date=d,
            date=adjust_for_weekend(d, entry.weekend_adjust),
            amount=amount,
            status="forecast" if entry.is_estimate else "confirmed",
            notes=entry.notes,
            recurrence=entry.recurrence if entry.is_recurring else None,
            match_text=entry.match_text,
            is_estimate=entry.is_estimate,
        ))
    return out


# ---------------------------------------------------------------------------
# Matching occurrences to real transactions
# ---------------------------------------------------------------------------

def _amount_ok(expected: float, actual: float, occ: Occurrence) -> bool:
    if expected == 0:
        return False
    diff = abs(abs(actual) - abs(expected))
    if occ.match_text:
        # Text identifies it; allow the amount to move (variable bills, raises)
        return diff <= abs(expected) * (0.6 if occ.is_estimate else 0.15)
    if occ.status == "forecast":
        return False  # an estimate without text can't be matched reliably
    return diff <= max(1.0, abs(expected) * 0.005)


def match_posted(occurrences: list[Occurrence], txns: list[Transaction], today: date) -> None:
    """Mark occurrences that already hit checking as posted. Each transaction matches at most once."""
    used: set[str] = set()
    for occ in sorted(occurrences, key=lambda o: (o.date, o.source_key)):
        if occ.status in ("posted", "skipped"):
            continue
        if occ.date > today + timedelta(days=MATCH_EARLY_DAYS):
            continue
        sign = 1 if occ.amount >= 0 else -1
        needle = occ.match_text.lower() if occ.match_text else None
        best = None
        for t in txns:
            if t.transaction_id in used:
                continue
            cash_amt = -t.amount  # Plaid: positive = debit
            if cash_amt * sign <= 0:
                continue
            delta = (t.date - occ.date).days
            if delta < -MATCH_EARLY_DAYS or delta > MATCH_LATE_DAYS:
                continue
            if needle and needle not in _txn_text(t):
                continue
            if not _amount_ok(occ.amount, cash_amt, occ):
                continue
            score = (abs(delta), abs(abs(cash_amt) - abs(occ.amount)))
            if best is None or score < best[0]:
                best = (score, t)
        if best:
            t = best[1]
            used.add(t.transaction_id)
            occ.status = "posted"
            occ.posted_transaction = {
                "transaction_id": t.transaction_id,
                "date": t.date,
                "amount": round(-t.amount, 2),
                "name": t.merchant_name or t.name,
                "pending": bool(t.pending),
            }


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def get_cushion(db: Session) -> float:
    row = db.get(AppSetting, "cashflow_cushion")
    try:
        return float(row.value) if row and row.value is not None else 0.0
    except ValueError:
        return 0.0


def set_cushion(db: Session, value: float) -> None:
    row = db.get(AppSetting, "cashflow_cushion")
    if row:
        row.value = str(value)
    else:
        db.add(AppSetting(key="cashflow_cushion", value=str(value)))


# ---------------------------------------------------------------------------
# Data freshness
# ---------------------------------------------------------------------------

def _days_since(ts, today: date) -> Optional[int]:
    if ts is None:
        return None
    d = ts.date() if hasattr(ts, "date") else ts
    return (today - d).days


def data_warnings(db: Session, checking: list[Account], today: date) -> list[dict]:
    """Problems with the underlying data that make the projection unreliable."""
    warnings = []

    for acct in checking:
        item = db.get(PlaidItem, acct.item_id)
        inst = (item.institution_name if item else None) or "the bank"
        label = f"{acct.nickname or acct.name}{f' ····{acct.mask}' if acct.mask else ''}"
        synced = _days_since(item.last_synced_at, today) if item else None
        if synced is None or synced > STALE_SYNC_DAYS:
            when = (f"since {item.last_synced_at.date().strftime('%b %-d')}"
                    if item and item.last_synced_at else "yet")
            warnings.append({
                "kind": "checking_sync",
                "severity": "error",
                "message": f"{label} hasn't synced {when} — the balance and posted transactions are out of date. "
                           f"Reconnect {inst} under Setup.",
            })
        elif acct.balance_updated_at is None or _days_since(acct.balance_updated_at, today) > STALE_SYNC_DAYS:
            warnings.append({
                "kind": "checking_balance",
                "severity": "warning",
                "message": f"{label} balance hasn't been refreshed recently. Click Refresh Balance.",
            })

    stale_cards = []
    for acct in db.query(Account).filter(Account.type == "credit", Account.is_excluded == False).all():
        if not acct.autopay_type:
            continue
        age = _days_since(acct.liabilities_updated_at, today)
        if age is None or age > STALE_STATEMENT_DAYS:
            stale_cards.append((acct.nickname or acct.name, acct.liabilities_updated_at))
    if stale_cards:
        oldest = min((t for _, t in stale_cards if t), default=None)
        since = f" (last updated {oldest.date().strftime('%b %-d')})" if oldest else ""
        warnings.append({
            "kind": "card_statements",
            "severity": "warning",
            "message": f"Statement balances and due dates are out of date for {', '.join(n for n, _ in stale_cards)}{since}. "
                       "Refresh them on the Credit Cards tab — card payments below may be wrong.",
        })
    return warnings


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------

def build_projection(db: Session, days: int, today: Optional[date] = None) -> dict:
    today = today or date.today()
    end = today + timedelta(days=days)
    start = today - timedelta(days=LOOKBACK_DAYS)

    checking = _checking_accounts(db)
    checking_ids = [a.account_id for a in checking]
    starting_balance = round(sum(a.balance or 0 for a in checking), 2)
    balance_times = [a.balance_updated_at for a in checking if a.balance_updated_at]
    balance_as_of = min(balance_times) if balance_times else None

    history_since = add_months(today, -6)
    checking_txns = (
        db.query(Transaction)
        .filter(Transaction.account_id.in_(checking_ids), Transaction.date >= history_since)
        .all()
        if checking_ids else []
    )

    # 1. Generate
    occurrences: list[Occurrence] = []
    for entry in db.query(CashflowEntry).filter(CashflowEntry.is_autopay == False).all():
        occurrences += _entry_occurrences(entry, start, end, checking_txns)
    for acct in db.query(Account).filter(Account.type == "credit", Account.is_excluded == False).all():
        occurrences += _card_occurrences(db, acct, today, start, end)
    for promo in db.query(PromoBalance).all():
        occurrences += _promo_occurrences(db, promo, start, end)

    # 2. Apply per-occurrence overrides
    overrides = {(o.source_key, o.occurrence_date): o for o in db.query(CashflowOverride).all()}
    for occ in occurrences:
        ov = overrides.get((occ.source_key, occ.scheduled_date))
        if not ov:
            continue
        occ.overridden = True
        if ov.amount is not None:
            occ.amount = ov.amount
        if ov.date is not None:
            occ.date = ov.date
        if ov.notes:
            occ.notes = ov.notes
        if ov.status in ("confirmed", "posted", "skipped"):
            occ.status = ov.status
        elif ov.amount is not None:
            occ.status = "confirmed"

    # 3. Match against real checking transactions (recent window only)
    recent = [t for t in checking_txns if t.date >= start - timedelta(days=MATCH_EARLY_DAYS)]
    match_posted(occurrences, recent, today)

    # 4. Split into buckets
    posted, skipped, upcoming, needs_attention = [], [], [], []
    for occ in occurrences:
        if occ.status == "posted":
            if occ.date >= start:
                posted.append(occ)
        elif occ.status == "skipped":
            skipped.append(occ)
        elif occ.date < today:
            # Scheduled in the past but not seen in checking yet — still expected; count it today
            occ.overdue = True
            needs_attention.append(occ)
            upcoming.append(occ)
        elif occ.date <= end:
            upcoming.append(occ)

    upcoming.sort(key=lambda o: (max(o.date, today), 0 if o.amount >= 0 else 1, o.name))

    # 5. Running balance
    cushion = get_cushion(db)
    running = starting_balance
    rows = []
    low = {"date": today, "balance": starting_balance}
    first_below = (
        {"date": today, "balance": starting_balance, "name": "Current balance"}
        if starting_balance < cushion else None
    )
    for occ in upcoming:
        running = round(running + occ.amount, 2)
        row = occ.to_dict()
        row["projected_date"] = max(occ.date, today)
        row["running_balance"] = running
        rows.append(row)
        if running < low["balance"]:
            low = {"date": row["projected_date"], "balance": running}
        if first_below is None and running < cushion:
            first_below = {"date": row["projected_date"], "balance": running, "name": occ.name}

    # Forecast items in the next 30 days that still need a real amount
    soon = today + timedelta(days=30)
    to_confirm = [r for r in rows if r["status"] == "forecast" and r["projected_date"] <= soon]

    return {
        "today": today,
        "end_date": end,
        "starting_balance": starting_balance,
        "balance_as_of": balance_as_of,
        "balance_accounts": [
            {"account_id": a.account_id, "name": a.nickname or a.name, "mask": a.mask,
             "balance": a.balance, "balance_updated_at": a.balance_updated_at}
            for a in checking
        ],
        "cushion": cushion,
        "data_warnings": data_warnings(db, checking, today),
        "low_point": low,
        "first_below_cushion": first_below,
        "ending_balance": running,
        "entries": rows,
        "needs_attention": [o.to_dict() for o in sorted(needs_attention, key=lambda o: o.date)],
        "to_confirm_count": len(to_confirm),
        "posted": [o.to_dict() for o in sorted(posted, key=lambda o: o.date, reverse=True)],
        "skipped": [o.to_dict() for o in sorted(skipped, key=lambda o: o.date)],
    }
