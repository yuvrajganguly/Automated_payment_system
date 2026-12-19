"""Inactive riders (by payout window), churn (missing from a company's latest
payout), recently onboarded riders missing from a file, and who added a rider."""

from __future__ import annotations

import base64
import io
from datetime import date, timedelta

from openpyxl import Workbook, load_workbook

from tests.conftest import make_person, make_rider
from tests.test_rent_due import _hdr, client  # noqa: F401  (fixture)

TODAY = date.today()


def _d(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _paid(db, pid, rider_id, company, end_days_ago, amount=100000):
    end = TODAY - timedelta(days=end_days_ago)
    db.execute(
        "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
        "event_type, amount, balance_after) VALUES (?,?,?,?,?,'PAYOUT',?,0)",
        (pid, rider_id, company, (end - timedelta(days=6)).isoformat(), end.isoformat(), amount),
    )


def _cycle(db, company, end_days_ago):
    end = TODAY - timedelta(days=end_days_ago)
    db.execute(
        "INSERT INTO company_cycles (company, cycle_start, cycle_end, week_bucket, processed_by) "
        "VALUES (?,?,?,'','t')",
        (company, (end - timedelta(days=6)).isoformat(), end.isoformat()),
    )


def _rider(db, name, rider_id, company, added_days_ago=60):
    pid = make_person(db, name, balance=0, arrears=0)
    make_rider(db, pid, rider_id, company, name)
    db.execute(
        "UPDATE rider_master SET created_at=? WHERE rider_id=? AND company=?",
        (_d(added_days_ago) + " 10:00:00", rider_id, company),
    )
    return pid


def test_the_window_decides_who_is_inactive(db, client):  # noqa: F811
    a = _rider(db, "Recent Ray", "M-1", "Myntra")
    _paid(db, a, "M-1", "Myntra", 3)
    b = _rider(db, "Tarun Das", "M-2", "Myntra")
    _paid(db, b, "M-2", "Myntra", 20)
    _rider(db, "Never Paid", "M-3", "Myntra", added_days_ago=40)
    _rider(db, "Brand New", "M-4", "Myntra", added_days_ago=1)
    off = _rider(db, "Switched Off", "M-5", "Myntra")
    db.execute("UPDATE rider_master SET is_active=0 WHERE rider_id='M-5'")
    del off
    db.commit()
    h = _hdr(client)

    def names(days):
        r = client.get(f"/api/inactive?days={days}", headers=h)
        assert r.status_code == 200, r.text
        return [x["display_name"] for x in r.json()]

    assert names(7) == ["Tarun Das", "Never Paid"]
    assert names(30) == ["Never Paid"]
    assert names(60) == []
    row = client.get("/api/inactive?days=7", headers=h).json()[0]
    assert row["last_paid"] == _d(20) and row["last_paid_company"] == "Myntra"
    assert row["days_since_paid"] == 20


def test_churn_lists_riders_missing_from_the_latest_payout(db, client):  # noqa: F811
    for ago in (0, 7, 14, 21, 28, 35):  # six Myntra cycles, newest first
        _cycle(db, "Myntra", ago)
    _cycle(db, "Jiffy", 2)
    stays = _rider(db, "Still Here", "M-10", "Myntra")
    _paid(db, stays, "M-10", "Myntra", 0)
    _paid(db, stays, "M-10", "Myntra", 7)
    gone = _rider(db, "Gone Gopal", "M-11", "Myntra")
    _paid(db, gone, "M-11", "Myntra", 14)
    moved = _rider(db, "Moved Mina", "M-12", "Myntra")
    make_rider(db, moved, "J-12", "Jiffy", "Moved Mina")
    _paid(db, moved, "M-12", "Myntra", 7)
    _paid(db, moved, "M-12", "Myntra", 21)
    _paid(db, moved, "J-12", "Jiffy", 2)
    old = _rider(db, "Long Gone", "M-13", "Myntra")
    _paid(db, old, "M-13", "Myntra", 35)  # only before the four-cycle lookback
    new_id = _rider(db, "New Id Nabin", "M-14", "Myntra")
    make_rider(db, new_id, "M-14B", "Myntra", "New Id Nabin")
    _paid(db, new_id, "M-14", "Myntra", 7)
    _paid(db, new_id, "M-14B", "Myntra", 0)  # same person, new id, still here
    db.commit()

    r = client.get("/api/inactive/churn", headers=_hdr(client))
    assert r.status_code == 200, r.text
    rows = {x["display_name"]: x for x in r.json()["rows"]}
    assert set(rows) == {"Gone Gopal", "Moved Mina"}
    # newest last appearance first
    assert [x["display_name"] for x in r.json()["rows"]] == ["Moved Mina", "Gone Gopal"]
    assert (
        rows["Gone Gopal"]["last_seen_end"] == _d(14) and rows["Gone Gopal"]["cycles_missed"] == 2
    )
    assert rows["Moved Mina"]["appearances"] == 2 and rows["Moved Mina"]["elsewhere"] == "Jiffy"
    myntra = next(c for c in r.json()["companies"] if c["company"] == "Myntra")
    assert myntra["latest"]["end"] == _d(0) and len(myntra["previous"]) == 4


def test_the_rider_page_says_who_added_each_id(db, client):  # noqa: F811
    pid = _rider(db, "Added Arun", "M-20", "Myntra")
    db.execute("UPDATE rider_master SET recruited_by='boss@t.test' WHERE rider_id='M-20'")
    db.execute("UPDATE users SET display_name='Office Boss' WHERE email='boss@t.test'")
    db.commit()
    r = client.get(f"/api/persons/{pid}", headers=_hdr(client))
    assert r.status_code == 200, r.text
    (rider,) = r.json()["riders"]
    assert rider["recruited_by_name"] == "Office Boss" and rider["added_on"] == _d(60)


def _myntra_file(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(
        [
            "Hub Code",
            "Hub Name",
            "Worker Code",
            "Worker Name",
            "Phone no",
            "Total Order Completed",
            "COD-Pending",
            "Final Payout",
        ]
    )
    for wc, name, pay in rows:
        ws.append(["H1", "Rajpur_mnow", wc, name, "", 10, 0, pay])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_recently_onboarded_riders_missing_from_the_file_are_listed(db, client):  # noqa: F811
    start, end = TODAY - timedelta(days=9), TODAY - timedelta(days=3)
    _rider(db, "In File", "M-30", "Myntra")
    _rider(db, "New Not Paid", "M-31", "Myntra", added_days_ago=10)  # within 14 days of end
    _rider(db, "Old Not Paid", "M-32", "Myntra", added_days_ago=30)  # too old
    _rider(db, "Joined Later", "M-33", "Myntra", added_days_ago=1)  # after the cycle end
    db.commit()
    data = {"company": "Myntra", "cycle_start": start.isoformat(), "cycle_end": end.isoformat()}
    files = {"file": ("w.xlsx", _myntra_file([("M-30", "In File", 1000)]), "application/x")}
    h = _hdr(client)
    r = client.post("/api/cycles/run", data={**data, "commit": "false"}, files=files, headers=h)
    assert r.status_code == 200, r.text
    recent = r.json()["result"]["recent_unpaid"]
    assert [x["rider_id"] for x in recent] == ["M-31"]
    assert any("not in this file" in w for w in r.json()["result"]["warnings"])

    r = client.post("/api/cycles/run", data={**data, "commit": "true"}, files=files, headers=h)
    assert r.status_code == 200, r.text
    wb = load_workbook(io.BytesIO(base64.b64decode(r.json()["xlsx"]["content_base64"])))
    cells = [c for row in wb["INACTIVE"].iter_rows(values_only=True) for c in row if c]
    assert any(str(c).startswith("Recently onboarded, NOT in this payout") for c in cells)
    assert "M-31" in cells and "M-32" not in cells


def test_new_riders_who_missed_their_first_payout(db, client):  # noqa: F811
    """Never paid, though their company ran a cycle ending at least a day
    after they joined: listed (whatever the window) and marked."""
    _cycle(db, "Myntra", 2)  # cycle ending 2 days ago
    _rider(db, "Missed Moni", "M-40", "Myntra", added_days_ago=5)  # joined before it ended
    _rider(db, "Same Day Sona", "M-41", "Myntra", added_days_ago=2)  # joined on the last day
    _rider(db, "Too New Tia", "M-42", "Myntra", added_days_ago=1)  # joined after it
    db.commit()
    rows = client.get("/api/inactive?days=30", headers=_hdr(client)).json()
    by = {x["display_name"]: x for x in rows}
    assert set(by) == {"Missed Moni"}
    assert by["Missed Moni"]["missed_payout"] == f"Myntra {_d(8)} → {_d(2)}"
    assert "Not in Myntra's payout" in by["Missed Moni"]["reason"]
