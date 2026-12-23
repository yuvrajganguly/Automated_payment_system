"""PAY sheet: credit coming into a payout (a referral bonus, a positive
adjustment, credit left from earlier) shows under Total Additions, and
deductions are only what was taken off — so on every row
Gross + Total Additions - Total Deductions = Net Release."""

from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook, load_workbook

from payout import output
from payout.domain.engine import process_cycle
from tests.conftest import make_person, make_rider


def _file(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["rider_id", "net_pay"])
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_credit_is_an_addition_and_deductions_never_go_negative(db):
    credit = make_person(db, "Credit Chandan", balance=50_000)  # ₹500 credit
    owing = make_person(db, "Owing Oindrila", balance=-30_000)  # ₹300 dues
    plain = make_person(db, "Plain Pintu", balance=0)
    make_rider(db, credit, "K1", "Kaptan", "Credit Chandan")
    make_rider(db, owing, "K2", "Kaptan", "Owing Oindrila")
    make_rider(db, plain, "K3", "Kaptan", "Plain Pintu")
    db.commit()
    res = process_cycle(
        "Kaptan",
        date(2026, 6, 1),
        date(2026, 6, 7),
        _file([("K1", 1000), ("K2", 1000), ("K3", 1000)]),
        commit=False,
    )
    ws = load_workbook(output.build_output(res, db))["PAY"]
    head = [c.value for c in ws[1]]
    assert head.index("Total Additions") == head.index("Gross Payout") + 1
    col = {h: i for i, h in enumerate(head)}
    rows = {
        r[col["Rider ID"]]: r
        for r in ws.iter_rows(min_row=2, values_only=True)
        if r[col["Rider ID"]] in ("K1", "K2", "K3")
    }

    def money(rid, name):
        return rows[rid][col[name]]

    # ₹500 credit: added, nothing deducted, ₹1,500 released
    assert money("K1", "Total Additions") == 500
    assert money("K1", "Total Deductions") == 0
    assert money("K1", "Net Release") == 1500
    assert money("K1", "Previous Dues") == 0
    # ₹300 dues: nothing added, ₹300 deducted
    assert money("K2", "Total Additions") == 0
    assert money("K2", "Previous Dues") == 300
    assert money("K2", "Total Deductions") == 300
    assert money("K2", "Net Release") == 700
    for rid in rows:
        assert money(rid, "Total Deductions") >= 0
        assert money(rid, "Gross Payout") + money(rid, "Total Additions") - money(
            rid, "Total Deductions"
        ) == money(rid, "Net Release")
