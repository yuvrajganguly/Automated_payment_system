"""Active riders = the riders in each company's own last payout."""

from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook

from payout.domain.engine import process_cycle
from tests.conftest import make_person, make_rider
from tests.test_rent_due import _hdr, client  # noqa: F401  (fixture)


def _file(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["rider_id", "rider_name", "hub", "total_del", "net_pay"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_only_the_riders_in_each_companys_last_payout(db, client):  # noqa: F811
    a = make_person(db, "Asha", balance=0)
    b = make_person(db, "Bilal", balance=0)
    make_rider(db, a, "70001", "Kaptan", "Asha")
    make_rider(db, b, "70002", "Kaptan", "Bilal")
    db.commit()
    # week 1: both rode; week 2: only Asha
    process_cycle(
        "Kaptan",
        date(2026, 11, 2),
        date(2026, 11, 8),
        _file([["70001", "Asha", "H1", 5, 900], ["70002", "Bilal", "H1", 5, 700]]),
        commit=True,
    )
    process_cycle(
        "Kaptan",
        date(2026, 11, 9),
        date(2026, 11, 15),
        _file([["70001", "Asha", "H1", 5, 1000]]),
        commit=True,
    )
    h = _hdr(client)
    r = client.get("/api/riders/active", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    (kap,) = [c for c in body["companies"] if c["company"] == "Kaptan"]
    assert (kap["cycle_end"], kap["riders"]) == ("2026-11-15", 1)
    ids = [x["rider_id"] for x in body["riders"] if x["company"] == "Kaptan"]
    assert ids == ["70001"]
    assert body["riders"][0]["payout"] == 1000.0
    only = client.get("/api/riders/active", params={"company": "Kaptan"}, headers=h).json()
    assert [c["company"] for c in only["companies"]] == ["Kaptan"]


def test_a_company_that_no_longer_exists_is_not_counted(db, client):  # noqa: F811
    """Kaptan and Nykaa were folded into Blitz and their companies rows
    removed; their last old cycle must not be counted as anyone's current
    payout."""
    p = make_person(db, "Old Kaptan Rider", balance=0)
    db.execute(
        "INSERT INTO company_cycles (company, cycle_start, cycle_end, week_bucket, processed_by) "
        "VALUES ('GoneCo', '2026-09-01', '2026-09-07', '', 't')"
    )
    db.execute(
        "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
        "event_type, amount, balance_after) "
        "VALUES (?, 'G-1', 'GoneCo', '2026-09-01', '2026-09-07', 'PAYOUT', 500, 0)",
        (p,),
    )
    db.commit()
    body = client.get("/api/riders/active", headers=_hdr(client)).json()
    assert "GoneCo" not in [c["company"] for c in body["companies"]]
    assert "G-1" not in [x["rider_id"] for x in body["riders"]]


def test_a_cycle_with_corrected_dates_still_finds_its_riders(db, client):  # noqa: F811
    """The November calendar repair moved runs to their real week in
    company_cycles and cycle_reporting_adjustments; the ledger rows keep the
    dates they were entered with. The list must follow the corrected week."""
    p = make_person(db, "Corrected Chandan", balance=0)
    make_rider(db, p, "70010", "Kaptan", "Corrected Chandan")
    db.execute(
        "INSERT INTO company_cycles (company, cycle_start, cycle_end, week_bucket, processed_by) "
        "VALUES ('Kaptan', '2026-11-08', '2026-11-14', '', 't')"
    )
    cur = db.execute(
        "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
        "event_type, amount, balance_after) "
        "VALUES (?, '70010', 'Kaptan', '2026-11-11', '2026-11-17', 'PAYOUT', 800, 0)",
        (p,),
    )
    db.execute(
        "INSERT INTO cycle_reporting_adjustments (company, original_start, original_end, "
        "corrected_start, corrected_end, excluded, through_transaction_id, recorded_through, "
        "reason) VALUES ('Kaptan', '2026-11-11', '2026-11-17', '2026-11-08', '2026-11-14', 0, "
        "?, '2026-11-18', 'test')",
        (cur.lastrowid,),
    )
    db.commit()
    body = client.get("/api/riders/active", headers=_hdr(client)).json()
    (kap,) = [c for c in body["companies"] if c["company"] == "Kaptan"]
    assert kap["riders"] == 1
    assert [x["rider_id"] for x in body["riders"] if x["company"] == "Kaptan"] == ["70010"]
