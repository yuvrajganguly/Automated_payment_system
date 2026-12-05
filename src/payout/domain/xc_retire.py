"""Retire the cross-company pending-rent bucket (December 2026).

``balances.pending_xc_rent`` held rent shortfalls outside a rider's dues so
"the next payout at another company" could recover them. Nothing displayed
it, and it only emptied when a later week's rent was charged to the same
rider — so riders who left, or returned their EV, kept it indefinitely. The
engine no longer parks anything there; this moves what is still parked into
the rider's dues, one XC_RENT_TO_CARRY ledger row each, dated today.

``clear_only`` names people whose parked amount the office has already
charged by hand (an ADJUSTMENT for the same money): theirs is emptied with a
zero-amount row recording why, so it is not charged twice.
"""

from __future__ import annotations

from datetime import date


def parked(conn) -> list[dict]:
    """Everyone with money still parked, largest first."""
    rows = conn.execute(
        "SELECT b.person_id, pr.display_name AS name, b.pending_xc_rent AS amount, "
        "       b.xc_origin_company AS company, b.xc_origin_cycle_end AS cycle_end, "
        "       COALESCE(b.current_balance, 0) AS balance "
        "FROM balances b JOIN person_registry pr ON pr.person_id = b.person_id "
        "WHERE COALESCE(b.pending_xc_rent, 0) > 0 ORDER BY b.pending_xc_rent DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def retire(conn, *, clear_only: set[int], created_by: str, today: date | None = None) -> list[dict]:
    """Move every parked amount into dues (or just clear it, for
    ``clear_only``). Returns one line per person: before/after balance."""
    day = (today or date.today()).isoformat()
    done = []
    for p in parked(conn):
        pid = int(p["person_id"])
        amount = int(round(p["amount"]))
        rider = conn.execute(
            "SELECT rider_id FROM rider_master WHERE person_id=? AND company=? "
            "ORDER BY is_active DESC LIMIT 1",
            (pid, p["company"] or ""),
        ).fetchone()
        clear = pid in clear_only
        after = p["balance"] if clear else p["balance"] - amount
        conn.execute(
            "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
            "event_type, amount, balance_after, remarks, created_by) "
            "VALUES (?,?,?,?,?,'XC_RENT_TO_CARRY',?,?,?,?)",
            (
                pid,
                rider["rider_id"] if rider else "",
                p["company"] or "",
                day,
                day,
                0 if clear else -amount,
                after,
                (
                    f"Parked rent shortfall Rs.{amount / 100:,.2f} ({p['company']}, cycle "
                    f"ending {p['cycle_end']}) cleared — already charged by hand"
                    if clear
                    else f"Parked rent shortfall ({p['company']}, cycle ending "
                    f"{p['cycle_end']}) moved into dues — cross-company holding retired"
                ),
                created_by,
            ),
        )
        conn.execute(
            "UPDATE balances SET current_balance=?, pending_xc_rent=0, xc_origin_company=NULL, "
            "xc_origin_cycle_end=NULL, last_updated=? WHERE person_id=?",
            (after, day, pid),
        )
        done.append({**p, "after": after, "cleared_only": clear})
    return done
