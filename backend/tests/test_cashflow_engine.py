"""Tests for the cashflow projection engine. Runs against in-memory SQLite:

    cd backend && DATABASE_URL=sqlite:// python -m pytest tests -q
"""
import os
from datetime import date, datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.cashflow_engine import build_projection, recurrence_dates, set_cushion
from app.models import (
    Account, Base, CashflowEntry, CashflowOverride, PlaidItem, PromoBalance, Transaction,
)

TODAY = date(2026, 12, 20)  # a Sunday


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    s.add(PlaidItem(item_id="item", access_token="x", institution_name="Bank of America",
                    last_synced_at=datetime(2026, 12, 20, 8, tzinfo=timezone.utc)))
    s.add(Account(account_id="chk", item_id="item", name="BofA Checking", type="depository",
                  subtype="checking", balance=10052.04,
                  balance_updated_at=datetime(2026, 12, 20, 8, tzinfo=timezone.utc)))
    s.commit()
    yield s
    s.close()


def _txn(db, tid, d, amount, name, account="chk", pending=False):
    db.add(Transaction(transaction_id=tid, account_id=account, item_id="item", name=name,
                       amount=amount, date=d, pending=pending))


def test_semimonthly_and_weekend_adjust(db):
    e = CashflowEntry(name="Verily Payroll", date=date(2026, 1, 1), amount=5858.57, is_recurring=True,
                      recurrence="semimonthly", second_day=15, weekend_adjust="before")
    db.add(e)
    db.commit()
    dates = recurrence_dates(e, date(2027, 1, 1), date(2027, 3, 31))
    assert dates == [date(2027, 1, 1), date(2027, 1, 15), date(2027, 2, 1), date(2027, 2, 15),
                     date(2027, 3, 1), date(2027, 3, 15)]
    proj = build_projection(db, 150, today=TODAY)
    by_sched = {r["scheduled_date"]: r for r in proj["entries"] if r["name"] == "Verily Payroll"}
    # 2027-05-01 is a Saturday → paid Friday 4/30
    assert by_sched[date(2027, 5, 1)]["date"] == date(2027, 4, 30)
    # 2027-01-15 is a Friday → unchanged
    assert by_sched[date(2027, 1, 15)]["date"] == date(2027, 1, 15)


def test_biweekly_and_bimonthly(db):
    kpmg = CashflowEntry(name="KPMG Payroll", date=date(2026, 12, 25), amount=4389.09,
                         is_recurring=True, recurrence="biweekly")
    sac = CashflowEntry(name="Sac Utilities", date=date(2026, 12, 19), amount=-266.79,
                        is_recurring=True, recurrence="bimonthly")
    assert recurrence_dates(kpmg, date(2026, 12, 1), date(2027, 1, 31)) == [
        date(2026, 12, 25), date(2027, 1, 8), date(2027, 1, 22)]
    assert recurrence_dates(sac, date(2026, 12, 1), date(2027, 4, 30)) == [
        date(2026, 12, 19), date(2027, 2, 19), date(2027, 4, 19)]


def test_posted_transactions_are_dropped_and_not_double_counted(db):
    db.add(CashflowEntry(name="Pedra Mortgage", date=date(2026, 12, 1), amount=-1861.58,
                         is_recurring=True, recurrence="monthly"))
    db.add(CashflowEntry(name="Sac Utilities", date=date(2026, 12, 19), amount=-266.79))
    # December mortgage posted on the 1st; utilities still pending in checking
    _txn(db, "t1", date(2026, 12, 1), 1861.58, "PEDRA MORTGAGE PMT")
    _txn(db, "t2", date(2026, 12, 19), 266.79, "SAC UTILITIES", pending=True)
    db.commit()
    proj = build_projection(db, 60, today=TODAY)
    names = [(r["name"], r["scheduled_date"]) for r in proj["entries"]]
    assert ("Sac Utilities", date(2026, 12, 19)) not in names
    assert ("Pedra Mortgage", date(2027, 1, 1)) in names
    assert {p["name"] for p in proj["posted"]} == {"Sac Utilities"}  # Dec 1 is outside the 14-day window
    assert proj["needs_attention"] == []


def test_unposted_past_item_counts_today_and_needs_attention(db):
    db.add(CashflowEntry(name="Gardening", date=date(2026, 12, 15), amount=-250.0))
    db.commit()
    proj = build_projection(db, 30, today=TODAY)
    assert len(proj["needs_attention"]) == 1
    row = proj["entries"][0]
    assert row["overdue"] and row["projected_date"] == TODAY
    assert row["running_balance"] == round(10052.04 - 250, 2)


def test_estimate_uses_history_and_matches_by_text(db):
    db.add(CashflowEntry(name="PG&E", date=date(2026, 9, 21), amount=-400.0, is_recurring=True,
                         recurrence="monthly", is_estimate=True, match_text="PGANDE"))
    for i, (d, amt) in enumerate([(date(2026, 9, 21), 520.0), (date(2026, 10, 21), 610.0),
                                  (date(2026, 11, 21), 575.0)]):
        _txn(db, f"p{i}", d, amt, "PGANDE WEB ONLINE")
    db.commit()
    proj = build_projection(db, 45, today=TODAY)
    jan = [r for r in proj["entries"] if r["name"] == "PG&E"][0]
    assert jan["status"] == "forecast"
    assert jan["amount"] == -568.33
    # December 21 occurrence is upcoming (tomorrow), forecast → counted in "to confirm"
    assert proj["to_confirm_count"] >= 1


def test_overrides_skip_change_and_confirm(db):
    e = CashflowEntry(name="Gardening", date=date(2027, 1, 1), amount=-250.0, is_recurring=True,
                      recurrence="monthly")
    db.add(e)
    db.commit()
    db.add(CashflowOverride(source_key=f"entry:{e.id}", occurrence_date=date(2027, 1, 1), status="skipped"))
    db.add(CashflowOverride(source_key=f"entry:{e.id}", occurrence_date=date(2027, 2, 1), amount=-400.0,
                            date=date(2027, 2, 5)))
    db.commit()
    proj = build_projection(db, 60, today=TODAY)
    rows = [r for r in proj["entries"] if r["name"] == "Gardening"]
    assert [r["scheduled_date"] for r in rows] == [date(2027, 2, 1)]
    assert rows[0]["amount"] == -400.0 and rows[0]["date"] == date(2027, 2, 5)
    assert rows[0]["status"] == "confirmed"
    assert len(proj["skipped"]) == 1


def test_card_autopay_statement_then_forecast_from_spend(db):
    db.add(Account(account_id="amz", item_id="item", name="Amazon Prime Card", type="credit",
                   subtype="credit card", statement_balance=1709.98, statement_due_date=date(2027, 1, 11),
                   minimum_payment=35, balance=2550.47, autopay_type="statement"))
    # Three full months of charges (Sep–Nov) averaging $900/mo, plus a payment that must be ignored
    for i, (d, amt) in enumerate([(date(2026, 9, 5), 800), (date(2026, 10, 5), 1000),
                                  (date(2026, 11, 5), 900), (date(2026, 11, 20), -1500)]):
        _txn(db, f"a{i}", d, amt, "AMAZON", account="amz")
    db.commit()
    proj = build_projection(db, 75, today=TODAY)
    rows = [r for r in proj["entries"] if r["source_type"] == "card"]
    assert rows[0]["date"] == date(2027, 1, 11) and rows[0]["amount"] == -1709.98
    assert rows[0]["status"] == "confirmed"
    assert rows[1]["date"] == date(2027, 2, 11) and rows[1]["amount"] == -900.0
    assert rows[1]["status"] == "forecast"


def test_card_minimum_paid_days_before_due(db):
    db.add(Account(account_id="dv", item_id="item", name="David's BofA Visa", type="credit",
                   subtype="credit card", statement_balance=19441.13, statement_due_date=date(2026, 12, 21),
                   minimum_payment=200, balance=19441.13, autopay_type="minimum",
                   autopay_timing="days_before_due", autopay_timing_value=3))
    db.commit()
    proj = build_projection(db, 40, today=TODAY)
    rows = [r for r in proj["entries"] if r["source_type"] == "card"]
    # Dec 18 payment not seen in checking → overdue; Jan 18 forecast
    assert rows[0]["scheduled_date"] == date(2026, 12, 18) and rows[0]["overdue"]
    assert rows[1]["scheduled_date"] == date(2027, 1, 18) and rows[1]["status"] == "forecast"


def test_promo_payoff_lump_sum_and_low_point(db):
    db.add(Account(account_id="dv", item_id="item", name="David's BofA Visa", type="credit",
                   subtype="credit card", balance=19441.13))
    db.add(PromoBalance(account_id="dv", description="Balance transfer", current_amount=20156.57,
                        promo_end_date=date(2027, 5, 15), promo_type="balance_transfer"))
    db.add(PromoBalance(account_id="dv", description="Rolled", current_amount=5000,
                        promo_end_date=date(2027, 3, 1), payoff_plan="rollover"))
    db.add(CashflowEntry(name="Tax refund", date=date(2027, 4, 10), amount=8000.0, is_estimate=True))
    db.commit()
    set_cushion(db, 3000)
    db.commit()
    proj = build_projection(db, 180, today=TODAY)
    promos = [r for r in proj["entries"] if r["source_type"] == "promo"]
    assert promos[0]["amount"] == 0.0 and promos[0]["payoff_plan"] == "rollover"
    assert promos[1]["date"] == date(2027, 5, 1)  # 14 days before May 15
    assert promos[1]["amount"] == -20156.57
    assert proj["low_point"]["date"] == date(2027, 5, 1)
    assert proj["low_point"]["balance"] == round(10052.04 + 8000 - 20156.57, 2)
    assert proj["first_below_cushion"]["date"] == date(2027, 5, 1)


def test_transaction_matches_only_one_occurrence(db):
    db.add(CashflowEntry(name="Rent A", date=date(2026, 12, 18), amount=-500.0))
    db.add(CashflowEntry(name="Rent B", date=date(2026, 12, 18), amount=-500.0))
    _txn(db, "r1", date(2026, 12, 18), 500.0, "CHECK 1043")
    db.commit()
    proj = build_projection(db, 14, today=TODAY)
    assert len(proj["posted"]) == 1
    assert len(proj["needs_attention"]) == 1


def test_card_minimums_stop_after_full_promo_payoff(db):
    db.add(Account(account_id="pf", item_id="item", name="PatientFi", type="credit", subtype="credit card",
                   statement_balance=2550, statement_due_date=date(2027, 1, 15), minimum_payment=75,
                   balance=2550, autopay_type="minimum"))
    db.add(PromoBalance(account_id="pf", description="0% 6 mo", current_amount=2550,
                        promo_end_date=date(2027, 4, 15)))
    db.commit()
    proj = build_projection(db, 180, today=TODAY)
    mins = [r["scheduled_date"] for r in proj["entries"] if r["source_type"] == "card"]
    assert mins == [date(2027, 1, 15), date(2027, 2, 15), date(2027, 3, 15)]


def test_data_warnings(db):
    proj = build_projection(db, 30, today=TODAY)
    assert proj["data_warnings"] == []

    item = db.get(PlaidItem, "item")
    item.last_synced_at = datetime(2026, 10, 11, 15, tzinfo=timezone.utc)
    db.add(Account(account_id="sw", item_id="item", name="Southwest Visa", type="credit", subtype="credit card",
                   statement_balance=9061.04, statement_due_date=date(2026, 7, 7), autopay_type="statement",
                   liabilities_updated_at=datetime(2026, 7, 10, tzinfo=timezone.utc)))
    db.commit()
    w = {x["kind"]: x["message"] for x in build_projection(db, 30, today=TODAY)["data_warnings"]}
    assert "since on Oct 11" not in w["checking_sync"]
    assert "hasn't synced since Oct 11" in w["checking_sync"] and "Reconnect Bank of America" in w["checking_sync"]
    assert "Southwest Visa (last updated Jul 10)" in w["card_statements"]
