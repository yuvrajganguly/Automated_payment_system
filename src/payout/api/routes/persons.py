"""Person profile + manual rider linking (merge)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from payout.api.auth import get_current_user, require_admin, require_recruiter
from payout.api.routes.riders import RIDER_OUT_SQL
from payout.api.schemas import (
    EvSummary,
    IdentityIn,
    LinkRidersIn,
    PersonOut,
    RiderOut,
    SplitPersonIn,
)
from payout.db import get_connection
from payout.db.references import drop_person_singletons, repoint_person
from payout.domain.activity import record_activity
from payout.domain.placeholders import retire_placeholders_everywhere

router = APIRouter()


def _rider_dict(row) -> dict:
    d = dict(row)
    d["is_active"] = bool(d["is_active"])
    return d


@router.get("/{person_id}")
def get_person(person_id: int, user: dict = Depends(get_current_user)) -> PersonOut:
    with get_connection() as conn:
        pr = conn.execute(
            "SELECT pr.person_id, pr.display_name, pr.deduction_company, pr.deduction_rider_id, "
            "       pr.aadhaar_no, pr.pan_no, "
            "       COALESCE(b.current_balance, 0)  AS current_balance, "
            "       COALESCE(ea.outstanding, 0)     AS arrears_outstanding "
            "FROM person_registry pr "
            "LEFT JOIN balances   b  ON b.person_id  = pr.person_id "
            "LEFT JOIN ev_arrears ea ON ea.person_id = pr.person_id "
            "WHERE pr.person_id=?",
            (person_id,),
        ).fetchone()
        if not pr:
            raise HTTPException(404, "Person not found")
        # Vehicle derived: EV when the person currently holds an open EV
        # assignment, BIKE otherwise — same rule as the riders list.
        riders = [
            RiderOut(**_rider_dict(r))
            for r in conn.execute(
                # One shared column list (riders.RIDER_OUT_SQL). This select
                # used to omit account_name and recruited_by, so the recruiter
                # app — whose person screen reads exactly this — showed a bank
                # holder name it had just saved as blank. The value was never
                # lost; it was never sent.
                f"SELECT {RIDER_OUT_SQL}, "
                # Who added each id, for the "Added by" line on the rider page.
                "  (SELECT COALESCE(NULLIF(u.display_name, ''), u.email) FROM users u "
                "    WHERE LOWER(u.email) = LOWER(rm.recruited_by)) AS recruited_by_name, "
                "  substr(rm.created_at, 1, 10) AS added_on "
                "FROM rider_master rm "
                "LEFT JOIN ev_assignments ea "
                "  ON ea.person_id = rm.person_id AND ea.returned_date IS NULL "
                "WHERE rm.person_id=? ORDER BY rm.company",
                (person_id,),
            )
        ]
        # u.status rides along so the app can offer the right action on this
        # page: a vehicle already in the workshop needs bringing back, not
        # sending in again, and without the status the only honest button was
        # none at all.
        ev_row = conn.execute(
            "SELECT a.ev_id, a.handover_date, a.rent_charged_through, "
            "       m.provider, m.model_name, m.weekly_rate, u.status "
            "FROM ev_assignments a "
            "JOIN ev_units  u ON u.ev_id    = a.ev_id "
            "JOIN ev_models m ON m.model_id = u.model_id "
            "WHERE a.person_id=? AND a.returned_date IS NULL",
            (person_id,),
        ).fetchone()
        # EV history (closed + open). Newest first.
        history_rows = conn.execute(
            "SELECT a.assignment_id, a.ev_id, a.handover_date, a.returned_date, "
            "       a.rent_charged_through, m.provider, m.model_name, m.weekly_rate "
            "FROM ev_assignments a "
            "JOIN ev_units  u ON u.ev_id    = a.ev_id "
            "JOIN ev_models m ON m.model_id = u.model_id "
            "WHERE a.person_id=? "
            "ORDER BY a.returned_date IS NULL DESC, "
            "         COALESCE(a.handover_date, a.created_at) DESC",
            (person_id,),
        ).fetchall()
    ev_summary = (
        EvSummary(
            ev_id=ev_row["ev_id"],
            provider=ev_row["provider"],
            model=ev_row["model_name"],
            weekly_rate=float(ev_row["weekly_rate"]),
            handover_date=ev_row["handover_date"],
            rent_charged_through=ev_row["rent_charged_through"],
            status=ev_row["status"],
        )
        if ev_row
        else None
    )
    ev_history = [
        {
            "assignment_id": h["assignment_id"],
            "ev_id": h["ev_id"],
            "provider": h["provider"],
            "model": h["model_name"],
            "weekly_rate": float(h["weekly_rate"]),
            "handover_date": h["handover_date"],
            "returned_date": h["returned_date"],
            "rent_charged_through": h["rent_charged_through"],
        }
        for h in history_rows
    ]
    # Recruiters see where a rider STANDS (balance, arrears) so they don't
    # ask for money that was already added — but never the ledger behind it
    # (2026-09-05; until then the two numbers were nulled for them too).
    out = PersonOut(
        person_id=pr["person_id"],
        display_name=pr["display_name"],
        deduction_company=pr["deduction_company"],
        deduction_rider_id=pr["deduction_rider_id"],
        aadhaar_no=pr["aadhaar_no"],
        pan_no=pr["pan_no"],
        current_balance=pr["current_balance"],
        arrears_outstanding=pr["arrears_outstanding"],
        riders=riders,
        ev=ev_summary,
        ev_history=ev_history,
    )
    return out


@router.post("/{person_id}/split")
def split_person(person_id: int, body: SplitPersonIn, user: dict = Depends(require_admin)) -> dict:
    """Carve a subset of the person's rider_master rows out into a brand-new
    person. Transactions and COD holds for those (rider_id, company) pairs
    follow. Balance and EV arrears split by the fractions provided (default:
    everything stays with the source). The open EV assignment optionally
    moves to the new person.
    """
    if not body.rider_ids:
        raise HTTPException(400, "Pick at least one (rider_id, company) to split off.")
    with get_connection() as conn:
        src = conn.execute(
            "SELECT person_id, display_name FROM person_registry WHERE person_id=?",
            (person_id,),
        ).fetchone()
        if not src:
            raise HTTPException(404, f"Person {person_id} not found")

        # Verify all the riders we're about to move actually belong to this person.
        existing = {
            (r["rider_id"], r["company"])
            for r in conn.execute(
                "SELECT rider_id, company FROM rider_master WHERE person_id=?",
                (person_id,),
            )
        }
        for spec in body.rider_ids:
            if (spec.rider_id, spec.company) not in existing:
                raise HTTPException(
                    400,
                    f"Rider {spec.rider_id}@{spec.company} doesn't belong to person {person_id}.",
                )
        if len(body.rider_ids) >= len(existing):
            raise HTTPException(
                400,
                "Splitting off every rider would leave the source person empty. "
                "Keep at least one rider on the source.",
            )

        # Create the new person row.
        first = body.rider_ids[0]
        new_name = (body.new_display_name or f"{src['display_name']} (split)").strip()
        cur = conn.execute(
            "INSERT INTO person_registry (display_name, deduction_company, deduction_rider_id) "
            "VALUES (?,?,?)",
            (new_name, first.company, first.rider_id),
        )
        new_pid = cur.lastrowid

        # Move each selected rider + all of its transactions and COD holds.
        for spec in body.rider_ids:
            conn.execute(
                "UPDATE rider_master SET person_id=? WHERE rider_id=? AND company=?",
                (new_pid, spec.rider_id, spec.company),
            )
            conn.execute(
                "UPDATE transactions SET person_id=? WHERE rider_id=? AND company=?",
                (new_pid, spec.rider_id, spec.company),
            )
            conn.execute(
                "UPDATE cod_holds SET person_id=? WHERE rider_id=? AND company=?",
                (new_pid, spec.rider_id, spec.company),
            )

        # ev_assignments — move the open assignment if asked, otherwise leave alone.
        if body.transfer_open_ev:
            conn.execute(
                "UPDATE ev_assignments SET person_id=? WHERE person_id=? AND returned_date IS NULL",
                (new_pid, person_id),
            )

        # Initialise new person's bookkeeping rows.
        conn.execute(
            "INSERT OR IGNORE INTO balances (person_id, current_balance, last_updated) "
            "VALUES (?,0,date('now'))",
            (new_pid,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO ev_arrears (person_id, total_missed, total_recovered, "
            "outstanding, last_updated) VALUES (?,0,0,0,date('now'))",
            (new_pid,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO status_tracking (person_id, status) VALUES (?, 'active')",
            (new_pid,),
        )

        # NOTE: pending_xc_rent intentionally stays with the source person.
        # The bucket represents a *specific* cycle's cross-company shortfall
        # tied to a specific company's run — it doesn't have a natural meaning
        # for a freshly-carved-off split, so the source keeps it. If you want
        # to clear it before splitting, post a manual adjustment first.
        # Optional money transfers.
        bf = max(0.0, min(1.0, body.transfer_balance_fraction or 0.0))
        af = max(0.0, min(1.0, body.transfer_arrears_fraction or 0.0))
        if bf > 0:
            row = conn.execute(
                "SELECT current_balance FROM balances WHERE person_id=?", (person_id,)
            ).fetchone()
            cur_bal = float(row["current_balance"] or 0)
            to_move = round(cur_bal * bf, 2)
            if to_move != 0:
                conn.execute(
                    "UPDATE balances SET current_balance = current_balance - ? WHERE person_id=?",
                    (to_move, person_id),
                )
                conn.execute(
                    "UPDATE balances SET current_balance = current_balance + ? WHERE person_id=?",
                    (to_move, new_pid),
                )
        if af > 0:
            arr = conn.execute(
                "SELECT total_missed, total_recovered, outstanding, "
                "       cod_missed, cod_recovered, cod_outstanding "
                "FROM ev_arrears WHERE person_id=?",
                (person_id,),
            ).fetchone()
            if arr:
                conn.execute(
                    "UPDATE ev_arrears SET "
                    "  total_missed    = total_missed    * (1-?), "
                    "  total_recovered = total_recovered * (1-?), "
                    "  outstanding     = outstanding     * (1-?), "
                    "  cod_missed      = cod_missed      * (1-?), "
                    "  cod_recovered   = cod_recovered   * (1-?), "
                    "  cod_outstanding = cod_outstanding * (1-?) "
                    "WHERE person_id=?",
                    (af, af, af, af, af, af, person_id),
                )
                conn.execute(
                    "UPDATE ev_arrears SET "
                    "  total_missed    = total_missed    + ?, "
                    "  total_recovered = total_recovered + ?, "
                    "  outstanding     = outstanding     + ?, "
                    "  cod_missed      = cod_missed      + ?, "
                    "  cod_recovered   = cod_recovered   + ?, "
                    "  cod_outstanding = cod_outstanding + ? "
                    "WHERE person_id=?",
                    (
                        (arr["total_missed"] or 0) * af,
                        (arr["total_recovered"] or 0) * af,
                        (arr["outstanding"] or 0) * af,
                        (arr["cod_missed"] or 0) * af,
                        (arr["cod_recovered"] or 0) * af,
                        (arr["cod_outstanding"] or 0) * af,
                        new_pid,
                    ),
                )
        conn.commit()

    return {
        "split": True,
        "source_person_id": person_id,
        "new_person_id": new_pid,
        "new_display_name": new_name,
        "moved_riders": [{"rider_id": s.rider_id, "company": s.company} for s in body.rider_ids],
    }


@router.post("/link")
def link_riders(body: LinkRidersIn, user: dict = Depends(require_admin)) -> dict:
    """Merge the secondary person into the primary. Primary keeps their
    person_id, display_name and history; all of secondary's rider_master rows,
    transactions, balance and arrears collapse into primary.

    Accepts either a pair of person IDs (preferred) or two (rider_id, company)
    tuples — for backwards compatibility with older API clients.
    """
    with get_connection() as conn:

        def resolve(pid, rid, co, side):
            if pid is not None:
                row = conn.execute(
                    "SELECT person_id FROM person_registry WHERE person_id=?", (pid,)
                ).fetchone()
                if not row:
                    raise HTTPException(404, f"{side} person_id {pid} not found")
                return row["person_id"]
            if rid and co:
                row = conn.execute(
                    "SELECT person_id FROM rider_master WHERE rider_id=? AND company=?", (rid, co)
                ).fetchone()
                if not row:
                    raise HTTPException(404, f"{side} rider {rid}@{co} not found")
                return row["person_id"]
            raise HTTPException(400, f"{side}: provide person_id or rider_id+company")

        primary = resolve(
            body.primary_person_id, body.primary_rider_id, body.primary_company, "primary"
        )
        secondary = resolve(
            body.secondary_person_id, body.secondary_rider_id, body.secondary_company, "secondary"
        )
        if primary == secondary:
            return {"merged": False, "reason": "Already same person", "person_id": primary}
        # Two collisions have to be settled BEFORE anything is re-pointed,
        # because both are UNIQUE-per-person and the UPDATE would raise.

        # ev_assignments: if BOTH sides hold an EV, the secondary's open row
        # cannot move, so close it as of today.
        primary_open = conn.execute(
            "SELECT 1 FROM ev_assignments WHERE person_id=? AND returned_date IS NULL",
            (primary,),
        ).fetchone()
        if primary_open:
            conn.execute(
                "UPDATE ev_assignments SET returned_date = date('now') "
                "WHERE person_id=? AND returned_date IS NULL",
                (secondary,),
            )
        # referrals.new_person_id is UNIQUE — one person cannot have been
        # referred twice. If both halves were, primary's row is the one kept;
        # the money itself is in `transactions`, which survives the merge, so
        # what is dropped is the bookkeeping row and not the payment record.
        dropped_referral = None
        if conn.execute("SELECT 1 FROM referrals WHERE new_person_id=?", (primary,)).fetchone():
            row = conn.execute(
                "SELECT id, installments_paid FROM referrals WHERE new_person_id=?", (secondary,)
            ).fetchone()
            if row:
                dropped_referral = {
                    "referral_id": int(row["id"]),
                    "installments_paid": int(row["installments_paid"] or 0),
                }
                conn.execute("DELETE FROM referrals WHERE new_person_id=?", (secondary,))

        # Everything that references person_registry moves from secondary to
        # primary BEFORE the secondary row is dropped, or the foreign key
        # blocks the DELETE and the merge 500s on the client.
        #
        # This walks db.references.PERSON_REFS rather than a list written out
        # here. The hand-written one it replaced covered six tables and missed
        # five that have real foreign keys — ev_closeouts, ev_closeout_reports,
        # referrals, rider_documents, money_requests — so merging anybody who
        # had a photo, a money request or a referral raised a foreign-key error
        # the client saw as a bare HTTP 500. That is the second time this list
        # has drifted (payment_lines was the first), which is why there is now
        # only one of it.
        repoint_person(conn, secondary, primary)

        # A referral whose referrer is now also its referee is somebody
        # referring themselves — possible only as a product of this merge, and
        # it would qualify for a bonus. Void it rather than delete it: unlike
        # the collision above there is no surviving row for this referral, so
        # the history is worth keeping visible.
        # Scoped to this person on purpose: a global predicate would also void
        # any self-referral already sitting in the data, which is somebody
        # else's problem and not this merge's to rewrite.
        conn.execute(
            "UPDATE referrals SET status='void', note = COALESCE(note || ' | ', '') || "
            "  'voided by person merge: referrer and referee are the same person' "
            "WHERE new_person_id=? AND referrer_person_id=? AND status <> 'void'",
            (primary, primary),
        )
        # balances: sum secondary's into primary's. This includes the
        # pending_xc_rent bucket — if both halves had an unresolved
        # cross-company rent shortfall, we sum them so neither is lost.
        # Primary's xc_origin_company / xc_origin_cycle_end are preserved;
        # secondary's origin is dropped because we keep one of them and
        # primary's is the more authoritative target for any subsequent
        # company that processes the merged person.
        bal = conn.execute(
            "SELECT current_balance, pending_xc_rent, xc_origin_company, "
            "       xc_origin_cycle_end "
            "FROM balances WHERE person_id=?",
            (secondary,),
        ).fetchone()
        if bal and (bal["current_balance"] or bal["pending_xc_rent"]):
            conn.execute(
                "INSERT OR IGNORE INTO balances (person_id, current_balance) VALUES (?, 0)",
                (primary,),
            )
            # Read primary's current xc state before summing.
            prim_xc = conn.execute(
                "SELECT pending_xc_rent, xc_origin_company, xc_origin_cycle_end "
                "FROM balances WHERE person_id=?",
                (primary,),
            ).fetchone()
            new_xc_amt = float(prim_xc["pending_xc_rent"] or 0) + float(bal["pending_xc_rent"] or 0)
            new_xc_origin = prim_xc["xc_origin_company"] or bal["xc_origin_company"]
            new_xc_cycle_end = prim_xc["xc_origin_cycle_end"] or bal["xc_origin_cycle_end"]
            conn.execute(
                "UPDATE balances SET "
                "  current_balance = current_balance + ?, "
                "  pending_xc_rent = ?, "
                "  xc_origin_company = ?, "
                "  xc_origin_cycle_end = ? "
                "WHERE person_id=?",
                (
                    bal["current_balance"] or 0,
                    new_xc_amt,
                    new_xc_origin if new_xc_amt > 0 else None,
                    new_xc_cycle_end if new_xc_amt > 0 else None,
                    primary,
                ),
            )
        # ev_arrears: sum the EV-rent + COD buckets.
        arr = conn.execute(
            "SELECT total_missed, total_recovered, outstanding, "
            "       cod_missed, cod_recovered, cod_outstanding "
            "FROM ev_arrears WHERE person_id=?",
            (secondary,),
        ).fetchone()
        if arr:
            conn.execute("INSERT OR IGNORE INTO ev_arrears (person_id) VALUES (?)", (primary,))
            conn.execute(
                "UPDATE ev_arrears SET "
                "  total_missed    = total_missed    + ?, "
                "  total_recovered = total_recovered + ?, "
                "  outstanding     = outstanding     + ?, "
                "  cod_missed      = cod_missed      + ?, "
                "  cod_recovered   = cod_recovered   + ?, "
                "  cod_outstanding = cod_outstanding + ? "
                "WHERE person_id=?",
                (
                    arr["total_missed"] or 0,
                    arr["total_recovered"] or 0,
                    arr["outstanding"] or 0,
                    arr["cod_missed"] or 0,
                    arr["cod_recovered"] or 0,
                    arr["cod_outstanding"] or 0,
                    primary,
                ),
            )
        # Drop secondary's singleton rows + the person_registry row last.
        drop_person_singletons(conn, secondary)
        # If one half carried a QSPEND placeholder where the other has the
        # real id, the placeholder has served its purpose.
        retired = retire_placeholders_everywhere(conn, primary)
        record_activity(
            conn,
            user,
            "person.merge",
            entity_type="person",
            entity_id=primary,
            person_id=primary,
            details={
                "merged_from_person_id": secondary,
                "placeholders_retired": retired,
                "dropped_referral": dropped_referral,
            },
        )
        conn.commit()
    return {
        "merged": True,
        "into_person_id": primary,
        "from_person_id": secondary,
        "placeholders_retired": retired,
    }


@router.patch("/{person_id}/identity")
def set_identity(person_id: int, body: IdentityIn, user: dict = Depends(require_recruiter)) -> dict:
    """Set or clear a person's Aadhaar / PAN numbers (admins and recruiters).
    A number already on another person is refused with that person named —
    it is the surest sign of a duplicate rider."""
    from payout.domain.activity import record_activity
    from payout.domain.identity import normalize_aadhaar, normalize_pan

    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(400, "Nothing to change")
    try:
        aadhaar = normalize_aadhaar(fields["aadhaar_no"]) if "aadhaar_no" in fields else None
        pan = normalize_pan(fields["pan_no"]) if "pan_no" in fields else None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with get_connection() as conn:
        cur = conn.execute(
            "SELECT display_name, aadhaar_no, pan_no FROM person_registry WHERE person_id=?",
            (person_id,),
        ).fetchone()
        if not cur:
            raise HTTPException(404, "Person not found")
        for col, val, label in (("aadhaar_no", aadhaar, "Aadhaar"), ("pan_no", pan, "PAN")):
            if col not in fields or not val:
                continue
            other = conn.execute(
                f"SELECT person_id, display_name FROM person_registry "
                f"WHERE {col}=? AND person_id<>?",
                (val, person_id),
            ).fetchone()
            if other:
                raise HTTPException(
                    409,
                    f"That {label} is already on #{other['person_id']} {other['display_name']}. "
                    "Same person? Use Link Riders.",
                )
        changes = {}
        if "aadhaar_no" in fields:
            conn.execute(
                "UPDATE person_registry SET aadhaar_no=? WHERE person_id=?", (aadhaar, person_id)
            )
            changes["aadhaar_no"] = {"from": cur["aadhaar_no"], "to": aadhaar}
        if "pan_no" in fields:
            conn.execute("UPDATE person_registry SET pan_no=? WHERE person_id=?", (pan, person_id))
            changes["pan_no"] = {"from": cur["pan_no"], "to": pan}
        record_activity(
            conn,
            user,
            "person.identity",
            entity_type="person",
            entity_id=person_id,
            label=cur["display_name"],
            person_id=person_id,
            details=changes,
        )
        conn.commit()
        row = conn.execute(
            "SELECT aadhaar_no, pan_no FROM person_registry WHERE person_id=?", (person_id,)
        ).fetchone()
    return {"person_id": person_id, "aadhaar_no": row["aadhaar_no"], "pan_no": row["pan_no"]}


@router.post("/{person_id}/rent-meter")
def set_rent_meter(person_id: int, payload: dict, user: dict = Depends(require_admin)) -> dict:
    """Set the open assignment's last billed day by hand.

    Body: {"through": ISO date (required), "reason": str (required)}

    Moves ``rent_charged_through`` forward to ``through`` and marks every day
    in between (old meter + 1 .. through) as accounted for: a RENT_WAIVED
    audit row (amount 0, ``days`` = days settled) and day-ledger rows with
    status 'waived' for days that had none. Nothing is collected, nothing is
    added to arrears — the days simply stop being owed, so neither the next
    cycle's catch-up nor the unbilled-days sweep will raise them again.
    Days already billed / missed / free are left as they are. Forward only:
    to make rent count again from an earlier day use the write-off card's
    "charge rent from".
    """
    from datetime import date as _date
    from datetime import timedelta as _td

    from payout.domain.ev_daily import _upsert_row
    from payout.domain.rent import _day_accounted, advance_rent_charged_through

    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "Setting the last billed day requires a reason.")
    try:
        through = _date.fromisoformat(str(payload.get("through") or ""))
    except ValueError:
        raise HTTPException(400, "through must be an ISO date")  # noqa: B904
    if through > _date.today():
        raise HTTPException(400, "The last billed day cannot be in the future.")
    with get_connection() as conn:
        a = conn.execute(
            "SELECT a.assignment_id, a.ev_id, a.handover_date, a.rent_charged_through, "
            "       m.weekly_rate, pr.display_name, pr.deduction_company, pr.deduction_rider_id "
            "FROM ev_assignments a "
            "JOIN ev_units u ON u.ev_id = a.ev_id "
            "JOIN ev_models m ON m.model_id = u.model_id "
            "JOIN person_registry pr ON pr.person_id = a.person_id "
            "WHERE a.person_id=? AND a.returned_date IS NULL",
            (person_id,),
        ).fetchone()
        if not a:
            raise HTTPException(404, "No open EV assignment for this person.")
        cur = a["rent_charged_through"] or a["handover_date"]
        cur_d = _date.fromisoformat(str(cur)[:10]) if cur else None
        if cur_d is not None and through <= cur_d:
            raise HTTPException(
                400,
                f"Rent is already billed through {cur_d.isoformat()}. The last billed day only "
                "moves forward; to bill again from an earlier day use the write-off card's "
                "'charge rent from'.",
            )
        first = (cur_d + _td(days=1)) if cur_d else through
        waived = []
        day = first
        while day <= through:
            if not _day_accounted(conn, person_id, a["ev_id"], day):
                waived.append(day)
            day += _td(days=1)
        bal = conn.execute(
            "SELECT current_balance FROM balances WHERE person_id=?", (person_id,)
        ).fetchone()
        txn_id = conn.execute(
            "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
            "event_type, amount, balance_after, days, remarks, created_by) "
            "VALUES (?,?,?,?,?,'RENT_WAIVED',0,?,?,?,?)",
            (
                person_id,
                a["deduction_rider_id"] or "",
                a["deduction_company"] or "",
                first.isoformat(),
                through.isoformat(),
                bal["current_balance"] if bal else 0,
                len(waived),
                f"Last billed day set to {through.isoformat()} ({a['ev_id']}; "
                f"{len(waived)} day(s) waived) — {reason}",
                user["email"],
            ),
        ).lastrowid
        daily = round(int(a["weekly_rate"]) / 7)
        for day in waived:
            _upsert_row(
                conn,
                ev_id=a["ev_id"],
                day=day,
                state="billable",
                person_id=person_id,
                daily_cost=daily,
                provider_cost=daily,
                billing_status="waived",
                cycle_event_id=txn_id,
            )
        advance_rent_charged_through(conn, person_id, through.isoformat())
        conn.commit()
    return {
        "person_id": person_id,
        "ev_id": a["ev_id"],
        "rent_charged_through": through.isoformat(),
        "previous": cur_d.isoformat() if cur_d else None,
        "days_waived": len(waived),
        "transaction_id": txn_id,
    }


@router.post("/{person_id}/arrears/write-off")
def write_off_arrears(person_id: int, payload: dict, user: dict = Depends(require_admin)) -> dict:
    """Write off EV-rent arrears that should never have been charged, with a
    mandatory reason (e.g. 'BlueDart-sponsored EV — rent not chargeable').

    Body: {"amount": rupees (optional; default = full outstanding),
           "reason": str (required),
           "charge_rent_from": ISO date (optional) — resets the open
           assignment's rent meter so billing starts on that day}

    Books: outstanding (and lifetime total_missed) shrink by the amount via a
    RENT_REVERSAL audit row; the oldest still-'missed' day-ledger rows are
    marked 'waived' (they leave the missed/aging numbers WITHOUT counting as
    collected money). Appears in the Corrections feed automatically.
    """
    from datetime import date as _date
    from datetime import timedelta as _td

    from payout.money import to_paise

    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "A write-off requires a reason.")
    charge_from = payload.get("charge_rent_from")
    with get_connection() as conn:
        pr = conn.execute(
            "SELECT display_name FROM person_registry WHERE person_id=?", (person_id,)
        ).fetchone()
        if not pr:
            raise HTTPException(404, "Person not found")
        row = conn.execute(
            "SELECT outstanding, total_missed FROM ev_arrears WHERE person_id=?", (person_id,)
        ).fetchone()
        out = int(row["outstanding"]) if row else 0
        amt = min(to_paise(payload["amount"]) if payload.get("amount") else out, out)
        if amt <= 0 and not charge_from:
            raise HTTPException(400, "Nothing to write off and no rent-start date given.")

        txn_id = None
        if amt > 0:
            # Scalar MAX/GREATEST differs across backends — compute in Python.
            new_tm = max(0, int(row["total_missed"]) - amt) if row else 0
            conn.execute(
                "UPDATE ev_arrears SET outstanding = outstanding - ?, "
                "total_missed = ?, last_updated=? WHERE person_id=?",
                (amt, new_tm, _date.today().isoformat(), person_id),
            )
            bal = conn.execute(
                "SELECT current_balance FROM balances WHERE person_id=?", (person_id,)
            ).fetchone()
            txn_id = conn.execute(
                "INSERT INTO transactions (person_id, rider_id, company, cycle_start, "
                "cycle_end, event_type, amount, balance_after, remarks, created_by) "
                "VALUES (?,?,?,?,?,'RENT_REVERSAL',?,?,?,?)",
                (
                    person_id,
                    "",
                    "",
                    _date.today().isoformat(),
                    _date.today().isoformat(),
                    amt,
                    bal["current_balance"] if bal else 0,
                    f"Arrears written off — {reason}",
                    user["email"],
                ),
            ).lastrowid
            # Waive the oldest missed day-rows: they leave the missed/aging
            # metrics without pretending the money was collected.
            remaining = amt
            for r in conn.execute(
                "SELECT ev_id, day, daily_cost FROM ev_daily_ledger "
                "WHERE assigned_person_id=? AND billing_status='missed' ORDER BY day",
                (person_id,),
            ).fetchall():
                dc = int(r["daily_cost"] or 0)
                if dc <= 0 or remaining < dc:
                    if dc > 0:
                        break
                    continue
                conn.execute(
                    "UPDATE ev_daily_ledger SET billing_status='waived', recovery_event_id=?, "
                    "last_updated=datetime('now') WHERE ev_id=? AND day=?",
                    (txn_id, r["ev_id"], r["day"]),
                )
                remaining -= dc

        meter_set = None
        if charge_from:
            try:
                cf = _date.fromisoformat(str(charge_from))
            except ValueError:
                raise HTTPException(400, "charge_rent_from must be an ISO date")  # noqa: B904
            meter_set = (cf - _td(days=1)).isoformat()
            conn.execute(
                "UPDATE ev_assignments SET rent_charged_through=? "
                "WHERE person_id=? AND returned_date IS NULL",
                (meter_set, person_id),
            )
        conn.commit()
    return {
        "written_off": amt,
        "reason": reason,
        "rent_charged_through": meter_set,
        "person_id": person_id,
    }
