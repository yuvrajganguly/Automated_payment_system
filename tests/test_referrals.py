"""Referrals: ₹250 to the referrer for each week the new rider earns ₹4,000+,
for any four such weeks (up to ₹1,000) — paid by the engine, shown in the
preview, noted on the referrer's payout row. A short week just waits for the
next; a referrer missing from a payout is paid at the next one they are in.
Referrals part-paid under the old 2 × ₹500 rule finish under it."""

from __future__ import annotations

import io
from datetime import date

import pytest
from openpyxl import Workbook

from payout.domain.engine import process_cycle
from tests.conftest import make_person, make_rider


def _file(rows, headers=("rider_id", "net_pay")):
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def client(db):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from payout.api import ratelimit
    from payout.api.app import app
    from payout.auth import hash_password

    db.executemany(
        "INSERT INTO users (email, password_hash, role, is_active) VALUES (?,?,?,1)",
        [
            ("rec@t.test", hash_password("Recruit-pass-1"), "recruiter"),
            ("boss@t.test", hash_password("Creator-pass-1"), "creator"),
        ],
    )
    db.commit()
    ratelimit.reset()
    with TestClient(app) as c:
        yield c


def _hdr(client, email="rec@t.test", pw="Recruit-pass-1"):
    r = client.post("/api/auth/login", data={"username": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _balance(db, pid):
    row = db.execute("SELECT current_balance FROM balances WHERE person_id=?", (pid,)).fetchone()
    return int(row["current_balance"]) if row else 0


def _setup(db, client):
    """Arjun (referrer, Kaptan) brings Bikash in on 1 June via the app."""
    rec = _hdr(client)
    arjun = make_person(db, "Arjun Das", balance=0)
    make_rider(db, arjun, "A1", "Kaptan", "Arjun Das")
    db.commit()
    r = client.post(
        "/api/riders",
        json={
            "company": "Kaptan",
            "name": "Bikash Roy",
            "rider_id": "B1",
            "referred_by_person_id": arjun,
        },
        headers=rec,
    )
    assert r.status_code in (200, 201), r.text
    assert r.json()["referred_by"] == "Arjun Das"
    bikash = r.json()["person_id"]
    db.execute("UPDATE rider_master SET created_at='2026-06-01 09:00:00' WHERE rider_id='B1'")
    db.commit()
    return rec, arjun, bikash


def test_referral_recorded_and_visible(db, client):
    rec, arjun, bikash = _setup(db, client)
    refs = client.get(f"/api/referrals?person_id={arjun}", headers=rec).json()
    assert len(refs) == 1 and refs[0]["status"] == "open" and refs[0]["new_name"] == "Bikash Roy"
    assert refs[0]["referrer_name"] == "Arjun Das" and refs[0]["created_by"] == "rec@t.test"
    assert client.get("/api/referrals?mine=1", headers=rec).json()[0]["id"] == refs[0]["id"]
    # One referrer per rider; no self-referral.
    r = client.post(
        "/api/referrals", json={"new_person_id": bikash, "referrer_person_id": arjun}, headers=rec
    )
    assert r.status_code == 409
    r = client.post(
        "/api/referrals", json={"new_person_id": arjun, "referrer_person_id": arjun}, headers=rec
    )
    assert r.status_code == 400
    rules = client.get("/api/referrals/rules", headers=rec).json()
    assert rules["bonus"] == 1000.0 and rules["installment_amount"] == 250.0
    assert rules["weeks"] == 4 and rules["week_min_earning"] == 4000.0


def _bonuses(r, arjun):
    return [(b["installment"], b["amount"]) for b in r.referral_bonuses if b["person_id"] == arjun]


def test_250_for_any_four_weeks_with_4000_earned(db, client):
    """Bikash joins Monday 1 June; weeks run Monday to Sunday from then."""
    rec, arjun, bikash = _setup(db, client)
    pay = lambda a, b: _file([("A1", a), ("B1", b)])  # noqa: E731
    wk = lambda d: (date(2026, 6, d), date(2026, 6, d + 6))  # noqa: E731

    # Week of 1 June: only ₹3,000. Nothing paid — and nothing revoked.
    r = process_cycle("Kaptan", *wk(1), pay(1000, 3000), commit=True)
    assert _bonuses(r, arjun) == []
    # Week of 8 June: ₹4,500 (his row is written after Arjun's, so it is paid
    # at Arjun's next payout). A dry run shows it and writes nothing.
    process_cycle("Kaptan", *wk(8), pay(1000, 4500), commit=True)
    r = process_cycle("Kaptan", *wk(15), pay(1000, 4000), commit=False)
    assert _bonuses(r, arjun) == [(1, 25000)]
    assert db.execute("SELECT installments_paid FROM referrals").fetchone()[0] == 0
    r = process_cycle("Kaptan", *wk(15), pay(1000, 4000), commit=True)
    a = next(x for x in r.pay_rows if x.person_id == arjun)
    assert a.referral_bonus == 25000 and a.released == 125000
    assert "for Bikash Roy" in a.referral_note
    ref = client.get(f"/api/referrals?person_id={bikash}", headers=rec).json()[0]
    assert ref["status"] == "paying" and ref["weeks_paid"] == "2"

    # Two short weeks, then two more good ones: weeks 3 (15 Jun), 6 and 7 pay.
    process_cycle("Kaptan", *wk(22), pay(1000, 100), commit=True)
    process_cycle("Kaptan", date(2026, 6, 29), date(2026, 7, 5), pay(1000, 100), commit=True)
    process_cycle("Kaptan", date(2026, 7, 6), date(2026, 7, 12), pay(1000, 5000), commit=True)
    process_cycle("Kaptan", date(2026, 7, 13), date(2026, 7, 19), pay(1000, 5000), commit=True)
    r = process_cycle("Kaptan", date(2026, 7, 20), date(2026, 7, 26), pay(1000, 5000), commit=True)
    ref = client.get(f"/api/referrals?person_id={bikash}", headers=rec).json()[0]
    assert ref["installments_paid"] == 4 and ref["status"] == "paid"
    assert ref["weeks_paid"] == "2,3,6,7"
    # A fifth good week never pays.
    r = process_cycle("Kaptan", date(2026, 7, 27), date(2026, 8, 2), pay(1000, 5000), commit=True)
    assert _bonuses(r, arjun) == []
    adj = db.execute(
        "SELECT remarks, amount FROM transactions WHERE person_id=? AND event_type='ADJUSTMENT' "
        "ORDER BY id",
        (arjun,),
    ).fetchall()
    assert [x["amount"] for x in adj] == [25000] * 4
    assert adj[0]["remarks"] == (
        "Referral bonus 1/4 — for Bikash Roy, who earned ₹4,500 in the week of 8 Jun"
    )


def test_an_absent_referrer_is_paid_at_the_next_payout_they_are_in(db, client):
    rec, arjun, bikash = _setup(db, client)
    only_b = lambda b: _file([("B1", b)])  # noqa: E731
    # Bikash has two good weeks; Arjun is in neither payout.
    process_cycle("Kaptan", date(2026, 6, 1), date(2026, 6, 7), only_b(4000), commit=True)
    process_cycle("Kaptan", date(2026, 6, 8), date(2026, 6, 14), only_b(4200), commit=True)
    assert db.execute("SELECT installments_paid FROM referrals").fetchone()[0] == 0
    # Arjun comes back: both weeks at once.
    r = process_cycle(
        "Kaptan", date(2026, 6, 15), date(2026, 6, 21), _file([("A1", 1000)]), commit=True
    )
    assert _bonuses(r, arjun) == [(1, 25000), (2, 25000)]
    a = next(x for x in r.pay_rows if x.person_id == arjun)
    assert a.referral_bonus == 50000 and a.referral_note.count("Bikash Roy") == 2


def test_the_payout_sheet_notes_who_the_referral_is_for(db, client):
    from openpyxl import load_workbook

    from payout import output

    rec, arjun, bikash = _setup(db, client)
    process_cycle("Kaptan", date(2026, 6, 1), date(2026, 6, 7), _file([("B1", 4000)]), commit=True)
    r = process_cycle(
        "Kaptan", date(2026, 6, 8), date(2026, 6, 14), _file([("A1", 1000)]), commit=False
    )
    ws = load_workbook(output.build_output(r, db))["PAY"]
    head = [c.value for c in ws[1]]
    row = next(row for row in ws.iter_rows(min_row=2, values_only=True) if row[1] == "A1")
    assert "Bikash Roy" in row[head.index("Notes")]


def test_a_longer_cycle_counts_by_its_days_in_each_week(db, client):
    from payout.domain.referrals import week_earnings

    rec, arjun, bikash = _setup(db, client)
    # A two-week cycle paying ₹10,000 puts ₹5,000 in each week.
    process_cycle(
        "Kaptan", date(2026, 6, 1), date(2026, 6, 14), _file([("B1", 10000)]), commit=True
    )
    assert week_earnings(db, bikash, date(2026, 6, 1), date(2026, 6, 7)) == 500000
    assert week_earnings(db, bikash, date(2026, 6, 8), date(2026, 6, 14)) == 500000


def test_a_referral_part_paid_under_the_old_rule_finishes_under_it(db, client):
    rec, arjun, bikash = _setup(db, client)
    db.execute(
        "UPDATE referrals SET weeks_paid=NULL, installments_paid=1, status='paying', "
        "qualified_on='2026-06-29', last_paid_cycle_end='2026-07-05'"
    )
    db.commit()
    r = process_cycle(
        "Kaptan", date(2026, 7, 6), date(2026, 7, 12), _file([("A1", 1000)]), commit=True
    )
    assert _bonuses(r, arjun) == [(2, 50000)]
    ref = client.get(f"/api/referrals?person_id={bikash}", headers=rec).json()[0]
    assert ref["status"] == "paid"


def test_no_bonus_when_the_new_rider_left_or_never_got_paid(db, client):
    rec, arjun, bikash = _setup(db, client)
    only_arjun = _file([("A1", 1000)])
    # Bikash never appears in a payout → no qualification, however long it has been.
    r = process_cycle("Kaptan", date(2026, 7, 6), date(2026, 7, 12), only_arjun, commit=True)
    assert r.referral_bonuses == []
    # He gets paid once, then leaves before four weeks are up → nothing.
    process_cycle(
        "Kaptan",
        date(2026, 7, 13),
        date(2026, 7, 19),
        _file([("A1", 1000), ("B1", 500)]),
        commit=True,
    )
    db.execute("UPDATE rider_master SET is_active=0 WHERE rider_id='B1'")
    db.commit()
    r = process_cycle("Kaptan", date(2026, 7, 20), date(2026, 7, 26), only_arjun, commit=True)
    assert r.referral_bonuses == []
    # Admin voids it: stays void even if he comes back.
    boss = _hdr(client, "boss@t.test", "Creator-pass-1")
    ref = client.get(f"/api/referrals?person_id={bikash}", headers=rec).json()[0]
    assert client.post(f"/api/referrals/{ref['id']}/void", headers=rec).status_code == 403
    assert client.post(f"/api/referrals/{ref['id']}/void", headers=boss).json()["status"] == "void"
    db.execute("UPDATE rider_master SET is_active=1 WHERE rider_id='B1'")
    db.commit()
    r = process_cycle("Kaptan", date(2026, 7, 27), date(2026, 8, 2), only_arjun, commit=True)
    assert r.referral_bonuses == []


def test_money_view_paid_due_and_still_possible(db, client):
    """Money → Referrals: what each referral has paid, what is due at the
    referrer's next payout, and what it can still pay."""
    rec, arjun, bikash = _setup(db, client)
    pay = lambda a, b: _file([("A1", a), ("B1", b)])  # noqa: E731
    wk = lambda d: (date(2026, 6, d), date(2026, 6, d + 6))  # noqa: E731
    process_cycle("Kaptan", *wk(8), pay(1000, 4500), commit=True)  # week 2 qualifies
    process_cycle("Kaptan", *wk(15), pay(1000, 4000), commit=True)  # pays week 2; week 3 waits

    assert client.get("/api/referrals/money", headers=rec).status_code == 403  # no money view
    boss = _hdr(client, "boss@t.test", "Creator-pass-1")
    r = client.get("/api/referrals/money", headers=boss)
    assert r.status_code == 200, r.text
    body = r.json()
    (row,) = body["referrals"]
    assert (row["new_name"], row["referrer_name"]) == ("Bikash Roy", "Arjun Das")
    assert row["weeks_paid"] == 1 and row["weeks_qualifying"] == 2
    assert (row["paid_out"], row["due_now"], row["still_possible"]) == (250.0, 250.0, 500.0)
    t = body["totals"]
    assert (t["referrals"], t["open"], t["paid_out"], t["due_now"]) == (1, 1, 250.0, 250.0)
    assert t["ledger_paid"] == 250.0
    (who,) = body["referrers"]
    assert who["referrer_name"] == "Arjun Das" and who["referrals"] == 1

    # A voided referral keeps what it paid and owes nothing more.
    client.post(f"/api/referrals/{row['id']}/void", headers=boss)
    row = client.get("/api/referrals/money", headers=boss).json()["referrals"][0]
    assert (row["paid_out"], row["due_now"], row["still_possible"]) == (250.0, 0.0, 0.0)
