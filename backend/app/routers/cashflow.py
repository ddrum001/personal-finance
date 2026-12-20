import os
import calendar
from datetime import date, date as Day, datetime, timedelta, timezone
from statistics import median, stdev as _stdev
from typing import Optional

import plaid
from fastapi import APIRouter, Depends, HTTPException, Query
from plaid.api import plaid_api
from plaid.model.accounts_balance_get_request import AccountsBalanceGetRequest
from dotenv import load_dotenv
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..cashflow_engine import RECURRENCES, build_projection, get_cushion, set_cushion
from ..database import get_db
from ..models import Account, CashflowEntry, CashflowOverride, PlaidItem, Transaction
from ..schemas import CashflowEntryCreate, CashflowEntryOut

load_dotenv()

router = APIRouter(prefix="/cashflow", tags=["cashflow"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _add_months(d: date, months: int) -> date:
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return d.replace(year=year, month=month, day=day)


def _plaid_client() -> plaid_api.PlaidApi:
    env_name = os.getenv("PLAID_ENV", "sandbox").lower()
    env_map = {
        "sandbox": plaid.Environment.Sandbox,
        "production": plaid.Environment.Production,
    }
    configuration = plaid.Configuration(
        host=env_map.get(env_name, plaid.Environment.Sandbox),
        api_key={
            "clientId": os.getenv("PLAID_CLIENT_ID"),
            "secret": os.getenv("PLAID_SECRET"),
        },
    )
    return plaid_api.PlaidApi(plaid.ApiClient(configuration))


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def _validate_entry(body: CashflowEntryCreate) -> None:
    if body.is_recurring and body.recurrence not in RECURRENCES:
        raise HTTPException(400, f"recurrence must be one of {', '.join(RECURRENCES)}")
    if body.weekend_adjust not in (None, "before", "after"):
        raise HTTPException(400, "weekend_adjust must be before, after or empty")
    if body.second_day is not None and not 1 <= body.second_day <= 31:
        raise HTTPException(400, "second_day must be 1-31")
    if body.match_text is not None and not body.match_text.strip():
        body.match_text = None


@router.get("/entries", response_model=list[CashflowEntryOut])
def list_entries(db: Session = Depends(get_db)):
    return db.query(CashflowEntry).order_by(CashflowEntry.date, CashflowEntry.id).all()


@router.post("/entries", response_model=CashflowEntryOut, status_code=201)
def create_entry(body: CashflowEntryCreate, db: Session = Depends(get_db)):
    _validate_entry(body)
    entry = CashflowEntry(**body.model_dump())
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


@router.put("/entries/{entry_id}", response_model=CashflowEntryOut)
def update_entry(entry_id: int, body: CashflowEntryCreate, db: Session = Depends(get_db)):
    _validate_entry(body)
    entry = db.get(CashflowEntry, entry_id)
    if not entry:
        raise HTTPException(404, "Entry not found")
    for k, v in body.model_dump().items():
        setattr(entry, k, v)
    db.commit()
    db.refresh(entry)
    return entry


@router.delete("/entries/{entry_id}", status_code=204)
def delete_entry(entry_id: int, db: Session = Depends(get_db)):
    entry = db.get(CashflowEntry, entry_id)
    if not entry:
        raise HTTPException(404, "Entry not found")
    (
        db.query(CashflowOverride)
        .filter(CashflowOverride.source_key == f"entry:{entry_id}")
        .delete(synchronize_session=False)
    )
    db.delete(entry)
    db.commit()


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------

@router.get("/suggestions")
def get_recurring_suggestions(
    months: int = Query(6, ge=3, le=12),
    db: Session = Depends(get_db),
):
    """
    Scan checking account transaction history to detect recurring patterns
    (paychecks, mortgage, utility ACH, etc.) and return them as suggested
    cashflow entries. Only looks at non-excluded checking accounts.
    """
    today = date.today()
    lookback_date = _add_months(today, -months)

    # Non-excluded checking accounts (same pool used for starting balance)
    checking_ids = [
        a.account_id for a in db.query(Account).all()
        if a.subtype == "checking" and not a.is_excluded
    ]
    if not checking_ids:
        return []

    transactions = (
        db.query(Transaction)
        .filter(
            Transaction.date >= lookback_date,
            Transaction.pending == False,
            Transaction.account_id.in_(checking_ids),
        )
        .all()
    )

    # Group by merchant_name → name
    groups: dict[str, list] = {}
    for txn in transactions:
        key = txn.merchant_name or txn.name
        if not key:
            continue
        groups.setdefault(key, []).append(txn)

    existing_names = {e.name.lower() for e in db.query(CashflowEntry).all()}

    suggestions = []
    for name, txns in groups.items():
        if len(txns) < 2:
            continue

        txns_sorted = sorted(txns, key=lambda t: t.date)
        dates = [t.date for t in txns_sorted]
        amounts = [t.amount for t in txns_sorted]

        intervals = [(dates[i + 1] - dates[i]).days for i in range(len(dates) - 1)]
        med_interval = median(intervals)

        # Classify cadence
        if 6 <= med_interval <= 8:
            recurrence = "weekly"
        elif 12 <= med_interval <= 16:
            recurrence = "biweekly"
        elif 27 <= med_interval <= 33:
            recurrence = "monthly"
        elif 83 <= med_interval <= 97:
            recurrence = "quarterly"
        else:
            continue

        # Require consistent intervals (cv ≤ 35%)
        if len(intervals) >= 2:
            if med_interval > 0 and _stdev(intervals) / med_interval > 0.35:
                continue

        # Require consistent amounts (cv ≤ 15%)
        med_amount = median(amounts)
        if med_amount == 0:
            continue
        if len(amounts) >= 2:
            if abs(med_amount) > 0 and _stdev(amounts) / abs(med_amount) > 0.15:
                continue

        # Skip if name already exists as a cashflow entry
        if name.lower() in existing_names:
            continue

        # Project next future occurrence
        next_date = dates[-1]
        while next_date <= today:
            if recurrence == "monthly":
                next_date = _add_months(next_date, 1)
            elif recurrence == "biweekly":
                next_date += timedelta(weeks=2)
            elif recurrence == "weekly":
                next_date += timedelta(weeks=1)
            elif recurrence == "quarterly":
                next_date = _add_months(next_date, 3)
            else:
                break

        # Plaid: positive = debit/expense, negative = credit/income
        # Cashflow: positive = income, negative = expense
        cashflow_amount = -round(med_amount, 2)

        suggestions.append({
            "name": name,
            "match_text": name,
            "amount": cashflow_amount,
            "recurrence": recurrence,
            "next_date": next_date,
            "occurrences": len(txns),
            "last_date": dates[-1],
        })

    suggestions.sort(key=lambda s: -abs(s["amount"]))
    return suggestions


@router.get("/projection")
def get_projection(
    days: int = Query(180, ge=7, le=400),
    db: Session = Depends(get_db),
):
    return build_projection(db, days)


# ---------------------------------------------------------------------------
# Per-occurrence overrides (confirm / change one / skip / mark paid)
# ---------------------------------------------------------------------------

class OverrideIn(BaseModel):
    source_key: str
    occurrence_date: Day
    status: Optional[str] = None      # None | confirmed | posted | skipped
    amount: Optional[float] = None
    date: Optional[Day] = None
    notes: Optional[str] = None


@router.put("/overrides")
def upsert_override(body: OverrideIn, db: Session = Depends(get_db)):
    if body.status not in (None, "confirmed", "posted", "skipped"):
        raise HTTPException(400, "Invalid status")
    if not body.source_key.split(":", 1)[0] in ("entry", "card", "promo"):
        raise HTTPException(400, "Invalid source_key")
    ov = (
        db.query(CashflowOverride)
        .filter(CashflowOverride.source_key == body.source_key,
                CashflowOverride.occurrence_date == body.occurrence_date)
        .first()
    )
    if not ov:
        ov = CashflowOverride(source_key=body.source_key, occurrence_date=body.occurrence_date)
        db.add(ov)
    ov.status = body.status
    ov.amount = body.amount
    ov.date = body.date
    ov.notes = body.notes
    db.commit()
    return {"ok": True}


@router.delete("/overrides", status_code=204)
def delete_override(
    source_key: str = Query(...),
    occurrence_date: date = Query(...),
    db: Session = Depends(get_db),
):
    (
        db.query(CashflowOverride)
        .filter(CashflowOverride.source_key == source_key,
                CashflowOverride.occurrence_date == occurrence_date)
        .delete(synchronize_session=False)
    )
    db.commit()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class CashflowSettings(BaseModel):
    cushion: float = 0.0


@router.get("/settings")
def get_settings(db: Session = Depends(get_db)):
    return {"cushion": get_cushion(db)}


@router.put("/settings")
def put_settings(body: CashflowSettings, db: Session = Depends(get_db)):
    set_cushion(db, body.cushion)
    db.commit()
    return {"cushion": body.cushion}


# ---------------------------------------------------------------------------
# Balance refresh (calls Plaid /accounts/balance/get)
# ---------------------------------------------------------------------------

@router.post("/balance/refresh")
def refresh_balances(db: Session = Depends(get_db)):
    items = db.query(PlaidItem).all()
    if not items:
        raise HTTPException(404, "No linked accounts.")

    client = _plaid_client()
    now = datetime.now(timezone.utc)
    updated = 0

    for item in items:
        try:
            resp = client.accounts_balance_get(
                AccountsBalanceGetRequest(access_token=item.access_token)
            )
            for acct_data in resp["accounts"]:
                acct = db.get(Account, acct_data["account_id"])
                if acct:
                    balances = acct_data.get("balances", {})
                    current, available = balances.get("current"), balances.get("available")
                    if acct.subtype == "checking" and available is not None:
                        # Available already reflects pending transactions, which the projection
                        # treats as posted — so this keeps the two consistent.
                        acct.balance = available
                    else:
                        acct.balance = current if current is not None else available
                    acct.balance_updated_at = now
                    updated += 1
        except plaid.ApiException:
            continue

    db.commit()
    return {"updated": updated}
