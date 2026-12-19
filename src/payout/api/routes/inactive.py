"""Inactive and churned riders, across every company.

**Inactive** (``GET /inactive?days=N``) — a person we still expect work from
who has not been paid in the last ``N`` days:

* "still expect work from" means they hold an open EV, or at least one rider
  id the recruiter has left switched on at a live company that pays its
  riders through us (paysheet, per-order or salary — a direct-pay or
  commission id never produces a payout, so its absence proves nothing);
* "paid" means a PAYOUT row in the ledger, at any company, for a cycle ending
  on or after ``today - N``. A person never paid counts once they were added
  more than ``N`` days ago.

The window is the whole rule, so 7 days lists more people than 30 and a year
lists only the long gone. (The view this replaced listed every EV holder who
had *ever* missed rent and used the window only for a label, so every window
showed the same people — riders paid last week among them.)

**Churn** (``GET /inactive/churn``) — per company, a person paid in at least
one of the company's four cycles before its latest one and missing from the
latest. A person paid under another of their ids at the same company is not
churned. ``elsewhere`` names the companies whose latest payout they *were* in,
so a rider who moved company is told apart from one who stopped.

Payout rows are read from ``reporting_transactions``, which drops the
duplicate windows the November 2026 calendar repair identified.
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query

from payout.api.auth import get_current_user
from payout.db import get_connection
from payout.money import to_rupees

router = APIRouter()

# Ids whose absence from a payout means something: the effective model is the
# id's own (Zomato sets it per id), else its company's.
_PAID_THROUGH_US = (
    "COALESCE(NULLIF(rm.payment_model, ''), c.payment_model, 'payout_file') "
    "IN ('payout_file', 'per_order', 'salary')"
)
CHURN_LOOKBACK = 4


def _money_cols(r) -> tuple[float, float]:
    return float(r["current_balance"] or 0), float(r["arrears_outstanding"] or 0)


@router.get("")
def list_inactive_riders(
    days: int = Query(14, ge=1, le=365),
    _: dict = Depends(get_current_user),
) -> list[dict]:
    today = date.today()
    cutoff = (today - timedelta(days=days)).isoformat()
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT pr.person_id, pr.display_name,
                   (SELECT MAX(t.cycle_end) FROM reporting_transactions t
                     WHERE t.person_id = pr.person_id AND t.event_type = 'PAYOUT')
                     AS last_paid,
                   (SELECT t.company FROM reporting_transactions t
                     WHERE t.person_id = pr.person_id AND t.event_type = 'PAYOUT'
                     ORDER BY t.cycle_end DESC, t.id DESC LIMIT 1)
                     AS last_paid_company,
                   (SELECT MIN(substr(rm.created_at, 1, 10)) FROM rider_master rm
                     WHERE rm.person_id = pr.person_id) AS added_on,
                   (SELECT GROUP_CONCAT(DISTINCT rm.company) FROM rider_master rm
                     WHERE rm.person_id = pr.person_id AND rm.is_active = 1) AS companies,
                   (SELECT GROUP_CONCAT(DISTINCT rm.hub) FROM rider_master rm
                     WHERE rm.person_id = pr.person_id AND rm.is_active = 1
                       AND rm.hub IS NOT NULL AND rm.hub <> '') AS hubs,
                   (SELECT GROUP_CONCAT(a.ev_id) FROM ev_assignments a
                     WHERE a.person_id = pr.person_id AND a.returned_date IS NULL) AS ev_ids,
                   (SELECT MAX(a.rent_charged_through) FROM ev_assignments a
                     WHERE a.person_id = pr.person_id AND a.returned_date IS NULL)
                     AS rent_charged_through,
                   COALESCE(b.current_balance, 0) AS current_balance,
                   COALESCE(ar.outstanding, 0)    AS arrears_outstanding
            FROM person_registry pr
            LEFT JOIN balances b    ON b.person_id  = pr.person_id
            LEFT JOIN ev_arrears ar ON ar.person_id = pr.person_id
            WHERE EXISTS (SELECT 1 FROM ev_assignments a
                           WHERE a.person_id = pr.person_id AND a.returned_date IS NULL)
               OR EXISTS (SELECT 1 FROM rider_master rm
                          LEFT JOIN companies c ON c.company_name = rm.company
                          WHERE rm.person_id = pr.person_id AND rm.is_active = 1
                            AND COALESCE(c.is_active, 1) = 1 AND {_PAID_THROUGH_US})
            """
        ).fetchall()

        missed = _missed_first_payout(conn, [r["person_id"] for r in rows if not r["last_paid"]])

    out: list[dict] = []
    for r in rows:
        last = str(r["last_paid"])[:10] if r["last_paid"] else None
        added = str(r["added_on"])[:10] if r["added_on"] else None
        miss = missed.get(r["person_id"]) if not last else None
        if last:
            if last >= cutoff:
                continue
        elif added and added >= cutoff and not miss:
            continue  # new, and no payout of theirs has been run since
        bal, arr = _money_cols(r)
        since = (today - date.fromisoformat(last)).days if last else None
        reasons = [
            f"Last paid by {r['last_paid_company']} for a cycle ending {last} ({since} days ago)"
            if last
            else f"Never paid (added {added or 'on an unknown date'})"
        ]
        if miss:
            reasons.append(
                f"Not in {miss['company']}'s payout for {miss['cycle_start']} → "
                f"{miss['cycle_end']}, run after they joined"
            )
        if r["ev_ids"]:
            reasons.append(f"Holds EV {r['ev_ids']}")
        if arr > 0:
            reasons.append(f"EV arrears {to_rupees(arr):,.0f}")
        if bal < 0:
            reasons.append(f"Dues {to_rupees(-bal):,.0f}")
        out.append(
            {
                "person_id": r["person_id"],
                "display_name": r["display_name"],
                "companies": r["companies"] or "",
                "hubs": r["hubs"] or "",
                "last_paid": last,
                "last_paid_company": r["last_paid_company"] or "",
                "days_since_paid": since,
                "added_on": added,
                # The first payout run for one of their companies, for a cycle
                # ending at least a day after the id was added, that did not
                # pay them. None when paid, or when no such run exists yet.
                "missed_payout": (
                    f"{miss['company']} {miss['cycle_start']} → {miss['cycle_end']}"
                    if miss
                    else None
                ),
                "ev_id": r["ev_ids"] or "",
                "rent_charged_through": r["rent_charged_through"],
                "current_balance": bal,
                "arrears_outstanding": arr,
                "reason": "; ".join(reasons),
            }
        )
    # Most recently gone first; never-paid at the end, newest additions first.
    paid = sorted((x for x in out if x["last_paid"]), key=lambda x: x["last_paid"], reverse=True)
    never = sorted(
        (x for x in out if not x["last_paid"]), key=lambda x: x["added_on"] or "", reverse=True
    )
    return paid + never


def _missed_first_payout(conn, person_ids: list[int]) -> dict[int, dict]:
    """For never-paid people: the earliest committed cycle of a company where
    they hold a switched-on id that pays through us, ending at least a day
    after that id was added. They could have been in it, and were not."""
    if not person_ids:
        return {}
    marks = ",".join("?" * len(person_ids))
    ids = conn.execute(
        "SELECT rm.person_id, rm.company, substr(rm.created_at, 1, 10) AS added_on "
        "FROM rider_master rm LEFT JOIN companies c ON c.company_name = rm.company "
        f"WHERE rm.person_id IN ({marks}) AND rm.is_active = 1 "
        "  AND COALESCE(c.is_active, 1) = 1 "
        f"  AND ({_PAID_THROUGH_US} "
        "       OR (c.parser_type = 'zomato' "
        "           AND COALESCE(rm.payment_model, '') NOT IN ('commission', 'direct')))",
        tuple(person_ids),
    ).fetchall()
    companies = sorted({r["company"] for r in ids})
    if not companies:
        return {}
    cycles: dict[str, list[tuple[str, str]]] = {}
    cmarks = ",".join("?" * len(companies))
    for c in conn.execute(
        f"SELECT company, cycle_start, cycle_end FROM company_cycles WHERE company IN ({cmarks}) "
        "ORDER BY cycle_end, cycle_start",
        tuple(companies),
    ).fetchall():
        cycles.setdefault(c["company"], []).append(
            (str(c["cycle_start"])[:10], str(c["cycle_end"])[:10])
        )
    out: dict[int, dict] = {}
    for r in ids:
        if not r["added_on"]:
            continue
        due = (date.fromisoformat(str(r["added_on"])[:10]) + timedelta(days=1)).isoformat()
        hit = next(((cs, ce) for cs, ce in cycles.get(r["company"], []) if ce >= due), None)
        if hit is None:
            continue
        best = out.get(r["person_id"])
        if best is None or hit[1] < best["cycle_end"]:
            out[r["person_id"]] = {
                "company": r["company"],
                "cycle_start": hit[0],
                "cycle_end": hit[1],
            }
    return out


@router.get("/churn")
def list_churned_riders(_: dict = Depends(get_current_user)) -> dict:
    """Missing from a company's latest payout, present in one of the four before."""
    with get_connection() as conn:
        cycles: dict[str, list[tuple[str, str]]] = {}
        for c in conn.execute(
            "SELECT cc.company, cc.cycle_start, cc.cycle_end FROM company_cycles cc "
            "LEFT JOIN companies co ON co.company_name = cc.company "
            "WHERE COALESCE(co.is_active, 1) = 1 "
            "ORDER BY cc.company, cc.cycle_end DESC, cc.cycle_start DESC"
        ).fetchall():
            span = (str(c["cycle_start"])[:10], str(c["cycle_end"])[:10])
            got = cycles.setdefault(c["company"], [])
            if span not in got:
                got.append(span)
        # Every company's latest cycle answers "paid elsewhere"; only a company
        # with a cycle before its latest can have churn.
        windows = {co: cyc[: CHURN_LOOKBACK + 1] for co, cyc in cycles.items()}
        if not any(len(cyc) >= 2 for cyc in windows.values()):
            return {"companies": [], "rows": []}
        oldest = min(cyc[-1][0] for cyc in windows.values())

        def cycle_of(company: str, end: str) -> int | None:
            """Index into the company's window (0 = latest) of the cycle a
            payout row belongs to, or None when it falls outside them."""
            for i, (cs, ce) in enumerate(windows.get(company, [])):
                if cs <= end <= ce:
                    return i
            return None

        # (company, person) -> {cycle index: set of rider ids paid}
        seen: dict[tuple[str, int], dict[int, set[str]]] = {}
        for t in conn.execute(
            "SELECT company, person_id, rider_id, cycle_end FROM reporting_transactions "
            "WHERE event_type = 'PAYOUT' AND cycle_end >= ?",
            (oldest,),
        ).fetchall():
            i = cycle_of(t["company"], str(t["cycle_end"])[:10])
            if i is None:
                continue
            seen.setdefault((t["company"], t["person_id"]), {}).setdefault(i, set()).add(
                t["rider_id"]
            )

        in_latest: dict[int, set[str]] = {}
        for (company, pid), by_cycle in seen.items():
            if 0 in by_cycle:
                in_latest.setdefault(pid, set()).add(company)

        churned = [
            (company, pid, by_cycle)
            for (company, pid), by_cycle in seen.items()
            if 0 not in by_cycle and any(1 <= i <= CHURN_LOOKBACK for i in by_cycle)
        ]
        people = {pid for _, pid, _ in churned}
        info: dict[int, dict] = {}
        if people:
            marks = ",".join("?" * len(people))
            for r in conn.execute(
                "SELECT pr.person_id, pr.display_name, "
                "       COALESCE(b.current_balance, 0) AS current_balance, "
                "       COALESCE(ar.outstanding, 0)    AS arrears_outstanding, "
                "       (SELECT GROUP_CONCAT(a.ev_id) FROM ev_assignments a "
                "         WHERE a.person_id = pr.person_id AND a.returned_date IS NULL) AS ev_ids "
                "FROM person_registry pr "
                "LEFT JOIN balances b    ON b.person_id  = pr.person_id "
                "LEFT JOIN ev_arrears ar ON ar.person_id = pr.person_id "
                f"WHERE pr.person_id IN ({marks})",
                tuple(people),
            ).fetchall():
                info[r["person_id"]] = dict(r)
            roster: dict[tuple[str, int], dict] = {}
            for r in conn.execute(
                "SELECT company, person_id, hub, is_active FROM rider_master "
                f"WHERE person_id IN ({marks})",
                tuple(people),
            ).fetchall():
                x = roster.setdefault((r["company"], r["person_id"]), {"hubs": set(), "on": False})
                if r["hub"]:
                    x["hubs"].add(r["hub"])
                x["on"] = x["on"] or bool(r["is_active"])
        else:
            roster = {}

    rows = []
    for company, pid, by_cycle in churned:
        last_i = min(by_cycle)
        cs, ce = windows[company][last_i]
        p = info.get(pid, {})
        ro = roster.get((company, pid), {"hubs": set(), "on": False})
        rows.append(
            {
                "person_id": pid,
                "display_name": p.get("display_name") or "",
                "company": company,
                "rider_ids": ", ".join(sorted(set().union(*by_cycle.values()))),
                "hubs": ", ".join(sorted(ro["hubs"])),
                "roster_on": ro["on"],
                "last_seen_start": cs,
                "last_seen_end": ce,
                "cycles_missed": last_i,
                "appearances": sum(1 for i in by_cycle if 1 <= i <= CHURN_LOOKBACK),
                "latest_cycle_end": windows[company][0][1],
                "elsewhere": ", ".join(sorted(in_latest.get(pid, set()) - {company})),
                "ev_id": p.get("ev_ids") or "",
                "current_balance": float(p.get("current_balance") or 0),
                "arrears_outstanding": float(p.get("arrears_outstanding") or 0),
            }
        )
    rows.sort(key=lambda x: (x["last_seen_end"], x["company"], x["display_name"]), reverse=True)
    return {
        "companies": [
            {
                "company": co,
                "latest": {"start": cyc[0][0], "end": cyc[0][1]},
                "previous": [{"start": s, "end": e} for s, e in cyc[1:]],
            }
            for co, cyc in sorted(windows.items())
            if len(cyc) >= 2
        ],
        "rows": rows,
    }
