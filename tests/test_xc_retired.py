"""The cross-company pending-rent bucket is retired (December 2026).

A rent shortfall at one company used to be parked outside the rider's dues,
invisible, until a later week's rent at the same rider swept it in. Now it
stays in dues, where every payout at every company recovers it; anything
still parked is moved into dues by `payout-manage retire-xc-pending` (or by
the rider's next payout)."""

from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook

from payout.domain.engine import process_cycle
from payout.domain.xc_retire import parked, retire
from tests.conftest import assign, make_ev, make_person, make_rider


def _file(rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["rider_id", "net_pay"])
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _bal(db, pid):
    r = db.execute(
        "SELECT current_balance, pending_xc_rent FROM balances WHERE person_id=?", (pid,)
    ).fetchone()
    return (int(r[0]), int(r[1])) if r else (0, 0)


def _two_company_rider(db):
    pid = make_person(db, "Two Jobs", balance=0, arrears=0)
    make_rider(db, pid, "J1", "Kaptan", "Two Jobs")
    make_rider(db, pid, "M1", "Jiffy", "Two Jobs")
    make_ev(db, "EV-XC1")
    assign(db, pid, "EV-XC1", charged_through="2026-06-30")
    db.commit()
    return pid


def test_a_shortfall_stays_in_dues_for_a_multi_company_rider(db):
    pid = _two_company_rider(db)
    process_cycle("Kaptan", date(2026, 7, 1), date(2026, 7, 7), _file([("J1", 100)]), commit=True)
    balance, pending = _bal(db, pid)
    assert pending == 0, "nothing is parked any more"
    assert balance < 0, "the unpaid rent is in his dues, where it shows"
    n = db.execute(
        "SELECT COUNT(*) FROM transactions WHERE event_type='XC_RENT_PENDING'"
    ).fetchone()[0]
    assert n == 0


def test_a_legacy_parked_amount_moves_into_dues_at_the_next_payout(db):
    pid = _two_company_rider(db)
    db.execute(
        "INSERT INTO balances (person_id, current_balance, pending_xc_rent, xc_origin_company, "
        "xc_origin_cycle_end) VALUES (?, 0, 50000, 'Jiffy', '2026-06-30') "
        "ON CONFLICT(person_id) DO UPDATE SET pending_xc_rent=50000, "
        "xc_origin_company='Jiffy', xc_origin_cycle_end='2026-06-30'",
        (pid,),
    )
    db.commit()
    process_cycle(
        "Kaptan", date(2026, 7, 1), date(2026, 7, 7), _file([("J1", 200000)]), commit=True
    )
    assert _bal(db, pid)[1] == 0
    row = db.execute(
        "SELECT amount FROM transactions WHERE person_id=? AND event_type='XC_RENT_TO_CARRY'",
        (pid,),
    ).fetchone()
    assert row and row[0] == -50000


def test_the_one_off_moves_parked_money_into_dues_and_clears_what_was_charged_by_hand(db):
    a = make_person(db, "Owes Parked", balance=-10000, arrears=0)
    b = make_person(db, "Charged By Hand", balance=-71500, arrears=0)
    for pid, amt in ((a, 87400), (b, 71501)):
        db.execute(
            "UPDATE balances SET pending_xc_rent=?, xc_origin_company='Myntra', "
            "xc_origin_cycle_end='2026-11-22' WHERE person_id=?",
            (amt, pid),
        )
    db.commit()
    assert {p["person_id"] for p in parked(db)} == {a, b}
    out = retire(db, clear_only={b}, created_by="t", today=date(2026, 12, 5))
    db.commit()
    assert parked(db) == []
    assert _bal(db, a) == (-97400, 0)
    assert _bal(db, b) == (-71500, 0), "already charged by hand: not charged again"
    rows = {
        r["person_id"]: r["amount"]
        for r in db.execute(
            "SELECT person_id, amount FROM transactions WHERE event_type='XC_RENT_TO_CARRY'"
        )
    }
    assert rows == {a: -87400, b: 0}
    assert {o["person_id"]: o["cleared_only"] for o in out} == {a: False, b: True}
