r"""Recruiter report: every rider each recruiter onboarded, and how many of them
are working now. Read-only.

"Working" is the app's own rule (payout/domain/worked.py): at least one of the
person's switched-on ids was in its company's most recent payout. A person is
"Too new to tell" when none of their ids could have been in a payout yet —
added after the company's last cycle began, or only at companies that do not
send us a paysheet — so they are not counted against the recruiter.

Counted per person, not per id: a rider onboarded at two companies by the same
recruiter is one recruit.

On the server (the app container already knows the database):

    sudo docker cp scripts/recruiter_report.py payout:/tmp/recruiter_report.py
    sudo docker exec payout python /tmp/recruiter_report.py --out /tmp/recruiters.xlsx
    sudo docker cp payout:/tmp/recruiters.xlsx ~/recruiters.xlsx

Locally, with a database URL or SQLite path as the first argument:

    python scripts/recruiter_report.py "postgresql://payout:payout@localhost:5432/payout"
"""

from __future__ import annotations

import os
import sys
from datetime import date

WORKING, NOT_WORKING, TOO_NEW = "Working", "Not working", "Too new to tell"


def recruits(conn) -> list[dict]:
    """One row per (recruiter, person) they onboarded."""
    from payout.domain.worked import _expectant, last_worked_sql, worked_person_sql

    sql = f"""
        SELECT LOWER(rm.recruited_by) AS recruiter,
               pr.person_id, pr.display_name,
               GROUP_CONCAT(rm.company || ' ' || rm.rider_id, ', ') AS rider_ids,
               MIN(substr(rm.created_at, 1, 10)) AS onboarded_on,
               MAX(rm.hub) AS hub,
               MAX(rm.mob_no) AS mob_no,
               CASE WHEN {_expectant("pr.person_id")} THEN 1 ELSE 0 END AS judged,
               CASE WHEN {worked_person_sql("pr.person_id")} THEN 1 ELSE 0 END AS working,
               {last_worked_sql("pr.person_id")} AS last_paid_cycle_end
        FROM rider_master rm
        JOIN person_registry pr ON pr.person_id = rm.person_id
        WHERE rm.recruited_by IS NOT NULL AND rm.recruited_by <> ''
        GROUP BY LOWER(rm.recruited_by), pr.person_id, pr.display_name
    """
    names = {
        (u["email"] or "").lower(): (u["display_name"] or u["email"])
        for u in conn.execute("SELECT email, display_name FROM users").fetchall()
    }
    rows = []
    for r in conn.execute(sql).fetchall():
        status = TOO_NEW if not r["judged"] else (WORKING if r["working"] else NOT_WORKING)
        rows.append(
            {
                "recruiter": names.get(r["recruiter"], r["recruiter"]),
                "recruiter_email": r["recruiter"],
                "person_id": r["person_id"],
                "name": r["display_name"],
                "rider_ids": r["rider_ids"] or "",
                "onboarded_on": r["onboarded_on"] or "",
                "hub": r["hub"] or "",
                "mob_no": r["mob_no"] or "",
                "status": status,
                "last_paid_cycle_end": str(r["last_paid_cycle_end"] or "")[:10],
            }
        )
    rows.sort(key=lambda x: (x["recruiter"].lower(), x["status"], x["name"] or ""))
    return rows


def summary(rows: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for r in rows:
        s = by.setdefault(
            r["recruiter_email"],
            {
                "recruiter": r["recruiter"],
                "email": r["recruiter_email"],
                "onboarded": 0,
                WORKING: 0,
                NOT_WORKING: 0,
                TOO_NEW: 0,
            },
        )
        s["onboarded"] += 1
        s[r["status"]] += 1
    out = []
    for s in by.values():
        judged = s[WORKING] + s[NOT_WORKING]
        s["working_pct"] = round(100 * s[WORKING] / judged, 1) if judged else None
        out.append(s)
    out.sort(key=lambda s: (-s[WORKING], -s["onboarded"], s["recruiter"].lower()))
    return out


def write_xlsx(path: str, rows: list[dict], summ: list[dict]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    head_fill, head_font = PatternFill("solid", fgColor="1F4E78"), Font(bold=True, color="FFFFFF")
    wb = Workbook()
    ws = wb.active
    ws.title = "By recruiter"
    heads = ["Recruiter", "Email", "Onboarded", WORKING, NOT_WORKING, TOO_NEW, "Working %"]
    ws.append(heads)
    for s in summ:
        ws.append(
            [
                s["recruiter"],
                s["email"],
                s["onboarded"],
                s[WORKING],
                s[NOT_WORKING],
                s[TOO_NEW],
                s["working_pct"],
            ]
        )
    if summ:
        n = len(summ) + 1
        ws.append(["TOTAL", "", *[f"=SUM({c}2:{c}{n})" for c in "CDEF"], ""])
        for cell in ws[n + 1]:
            cell.font = Font(bold=True)
    riders = wb.create_sheet("Riders")
    rheads = [
        "Recruiter",
        "Person ID",
        "Name",
        "Rider IDs",
        "Onboarded on",
        "Hub",
        "Phone",
        "Status",
        "Last paid (cycle end)",
    ]
    riders.append(rheads)
    for r in rows:
        riders.append(
            [
                r["recruiter"],
                r["person_id"],
                r["name"],
                r["rider_ids"],
                r["onboarded_on"],
                r["hub"],
                r["mob_no"],
                r["status"],
                r["last_paid_cycle_end"],
            ]
        )
    for sheet in (ws, riders):
        for cell in sheet[1]:
            cell.fill, cell.font = head_fill, head_font
        for col in sheet.columns:
            width = max(len(str(c.value or "")) for c in col)
            sheet.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 45)
        sheet.freeze_panes = "A2"
    wb.save(path)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out_path = (
        sys.argv[sys.argv.index("--out") + 1]
        if "--out" in sys.argv
        else f"recruiters_{date.today():%Y%m%d}.xlsx"
    )
    args = [a for a in args if a != out_path]
    if args:  # database before the app reads its config
        if args[0].startswith(("postgres://", "postgresql://")):
            os.environ["PAYOUT_DB_URL"] = args[0]
        else:
            os.environ["PAYOUT_DB"] = args[0]
    from payout.db import get_connection

    with get_connection() as conn:
        rows = recruits(conn)
    summ = summary(rows)
    print(f"{'Recruiter':<28}{'Onboarded':>10}{'Working':>9}{'Not':>6}{'New':>6}{'Work %':>8}")
    for s in summ:
        pct = "-" if s["working_pct"] is None else f"{s['working_pct']:.0f}%"
        print(
            f"{s['recruiter'][:27]:<28}{s['onboarded']:>10}{s[WORKING]:>9}"
            f"{s[NOT_WORKING]:>6}{s[TOO_NEW]:>6}{pct:>8}"
        )
    t = {k: sum(s[k] for s in summ) for k in ("onboarded", WORKING, NOT_WORKING, TOO_NEW)}
    print(f"{'TOTAL':<28}{t['onboarded']:>10}{t[WORKING]:>9}{t[NOT_WORKING]:>6}{t[TOO_NEW]:>6}")
    write_xlsx(out_path, rows, summ)
    print(f"\nSaved {out_path}: 'By recruiter' summary and every rider on 'Riders'.")


if __name__ == "__main__":
    main()
