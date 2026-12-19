"""Rider routes: list, create, bulk-upload, fetch one."""

from __future__ import annotations

from io import BytesIO

import pandas as pd
from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Response, UploadFile

from payout.api.auth import get_current_user, no_recruiter, require_admin, require_recruiter
from payout.api.routes.hubs import placeholder_pool_sql, sees_placeholder_pool, zone_scope
from payout.api.schemas import ExportSelection, RenameRiderIdIn, RiderIn, RiderOut, RiderPatch
from payout.db import get_connection
from payout.db.references import rename_rider_id as rewrite_rider_id
from payout.domain.activity import diff_fields, record_activity
from payout.domain.duplicates import find_duplicate_people
from payout.domain.placeholders import PLACEHOLDER_PREFIX, retire_placeholders
from payout.domain.referrals import ReferralError, create_referral
from payout.domain.worked import active_person_sql, last_worked_sql
from payout.exports import xlsx_response
from payout.ingest.importer import _init_person
from payout.money import to_paise
from payout.parsers.base import match_column

router = APIRouter()


# Built once: "has a paysheet company paid this person for a cycle ending in
# the last 12 days". Distinct from rm.is_active, which is a roster flag an
# operator sets by hand and which nothing keeps honest.
_ACTIVE = active_person_sql("rm.person_id")
_LAST_WORKED = last_worked_sql("rm.person_id")


# The columns every RiderOut is built from, in one place.
#
# This list has now drifted three times, each time the same way and each time
# invisible: a column perfectly writable through PATCH, missing from a SELECT
# that feeds the same model, so the value saved fine and came back blank.
# ``account_name`` was missing from the PATCH response (a client folding that
# response into its cache then showed the account as the rider's own), and it
# was missing from ``GET /persons/{id}`` as well — which is the screen the
# recruiter app shows after an edit, so recruiters reported adding bank details
# that "did not stick" when the data was on disk the whole time.
#
# Anything added to RiderOut belongs here, and ``tests/test_rider_out_columns``
# fails when a route builds a RiderOut from a narrower set.
RIDER_OUT_SQL = (
    "rm.person_id, rm.rider_id, rm.company, rm.name, rm.hub, "
    "CASE WHEN ea.assignment_id IS NOT NULL THEN 'EV' ELSE 'BIKE' END AS vehicle, "
    "rm.account_no, rm.account_name, rm.ifsc, rm.mob_no, rm.is_active, rm.salary, "
    "rm.recruited_by, rm.payment_model"
)


def _rider_dict(row) -> dict:
    d = dict(row)
    d["is_active"] = bool(d["is_active"])
    if "working" in d:
        d["working"] = bool(d["working"])
    return d


def _next_placeholder_rider_id(conn, company: str) -> str:
    """Generate a unique placeholder rider_id for riders whose company-issued
    ID hasn't been assigned yet. Format: ``QSPEND<NNNN>`` scoped per company."""
    row = conn.execute(
        "SELECT rider_id FROM rider_master "
        "WHERE company=? AND rider_id LIKE ? "
        "ORDER BY rider_id DESC LIMIT 1",
        (company, f"{PLACEHOLDER_PREFIX}%"),
    ).fetchone()
    n = 1
    if row:
        try:
            n = int(row["rider_id"].replace(PLACEHOLDER_PREFIX, "")) + 1
        except ValueError:
            n = 1
    return f"{PLACEHOLDER_PREFIX}{n:04d}"


def _find_existing_rider(
    conn, name: str, company: str, account_no: str | None = None
) -> dict | None:
    """Return an existing rider_master row when this rider already exists by
    (name, company) — case-insensitive — or by (account_no, company) when an
    account_no is provided."""
    row = conn.execute(
        "SELECT rider_id, company, person_id, name FROM rider_master "
        "WHERE company=? AND LOWER(name)=LOWER(?) LIMIT 1",
        (company, name),
    ).fetchone()
    if row:
        return dict(row)
    if account_no and str(account_no).strip():
        row = conn.execute(
            "SELECT rider_id, company, person_id, name FROM rider_master "
            "WHERE company=? AND account_no=? AND account_no <> '' LIMIT 1",
            (company, str(account_no).strip()),
        ).fetchone()
        if row:
            return dict(row)
    return None


def _account_owner_elsewhere(conn, account_no, person_id):
    """If ``account_no`` is already on file at any rider_master row for a
    *different* person_id, return that conflicting row. Otherwise None.

    Empty / null account_no never conflicts. Comparison ignores surrounding
    whitespace; we don't normalise leading zeros etc. because banks vary.
    Pass ``person_id=None`` when creating a brand-new person — any existing
    holder of the account is then a conflict.
    """
    if not account_no or not str(account_no).strip():
        return None
    acct = str(account_no).strip()
    rows = conn.execute(
        "SELECT rider_id, company, person_id, name "
        "FROM rider_master WHERE account_no = ? AND account_no <> ''",
        (acct,),
    ).fetchall()
    for r in rows:
        if person_id is None or r["person_id"] != person_id:
            return dict(r)
    return None


def _conflict_message(conflict: dict, action: str = "save") -> str:
    return (
        f"That account number is already on file for "
        f"person_id={conflict['person_id']} ({conflict['name'] or 'unknown'}, "
        f"rider_id={conflict['rider_id']} @ {conflict['company']}). "
        f"Cannot {action} the same account against a different person. "
        f"Use 'Link riders' if this is actually the same person across companies."
    )


def _insert_rider_into_db(
    conn,
    *,
    rider_id,
    company,
    name,
    hub,
    vehicle,
    account_no,
    ifsc,
    person_id=None,
    mob_no=None,
    recruited_by=None,
    account_name=None,
):
    """Shared write path used by both POST and bulk import.
    Returns (created: bool, rider_id: str, person_id: int).
    Raises HTTPException(400) on unknown company; HTTPException(409) on
    (rider_id, company) PK collision.

    When ``person_id`` is supplied the new rider_master row is attached to that
    existing person directly (skipping the display_name lookup) — used when
    adding a person to a second company."""
    if not conn.execute("SELECT 1 FROM companies WHERE company_name=?", (company,)).fetchone():
        raise HTTPException(400, f"Unknown company {company!r}")
    if not rider_id:
        rider_id = _next_placeholder_rider_id(conn, company)
    if conn.execute(
        "SELECT 1 FROM rider_master WHERE rider_id=? AND company=?",
        (rider_id, company),
    ).fetchone():
        raise HTTPException(409, f"Rider {rider_id} already exists for {company}")
    if person_id is not None:
        if not conn.execute(
            "SELECT 1 FROM person_registry WHERE person_id=?", (person_id,)
        ).fetchone():
            raise HTTPException(404, f"Person {person_id} not found")
        # Account already owned by a different person?
        conflict = _account_owner_elsewhere(conn, account_no, person_id)
        if conflict:
            raise HTTPException(409, _conflict_message(conflict, "add"))
    else:
        # NEVER link on name alone. Rider names collide constantly ("Amit
        # Naskar" exists at two companies as two different people) and a
        # silent merge corrupts both ledgers — this used to attach any new
        # rider to the first person with the same display_name. A new rider
        # without an explicit person_id gets a NEW person; attaching to an
        # existing one is a deliberate act (pass person_id, or use the
        # onboarding "link" action). Any existing holder of this bank
        # account is still a conflict, and the 409 names the owner so the
        # operator can link explicitly if it really is the same person.
        conflict = _account_owner_elsewhere(conn, account_no, None)
        if conflict:
            raise HTTPException(409, _conflict_message(conflict, "create"))
        cur = conn.execute(
            "INSERT INTO person_registry (display_name, deduction_company, deduction_rider_id) "
            "VALUES (?,?,?)",
            (name, company, rider_id),
        )
        person_id = cur.lastrowid
        _init_person(conn, person_id)
    # Default to BIKE when nothing was supplied — that's the safe assumption
    # for any rider not on an EV. (The runtime display value is still derived
    # from EV-assignment status in list/lookup queries, so this is mostly for
    # raw exports and any future direct selects on rider_master.)
    veh = (vehicle or "").strip().upper() or "BIKE"
    conn.execute(
        "INSERT INTO rider_master (rider_id, company, person_id, name, hub, vehicle, "
        "account_no, ifsc, mob_no, recruited_by, account_name) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            rider_id,
            company,
            person_id,
            name,
            hub,
            veh,
            account_no,
            ifsc,
            (mob_no or "").strip() or None,
            recruited_by,
            # Blank means "the rider's own name". Storing the rider's name
            # here instead would lose that, and go stale the first time a
            # spelling is corrected.
            (account_name or "").strip() or None,
        ),
    )
    # A real id tagged to a person who was carrying a system placeholder at
    # this company: the placeholder is retired (history moves onto the real id).
    retire_placeholders(conn, person_id, company, rider_id)
    return True, rider_id, person_id


@router.post("/rename-rider-id")
def rename_rider_id(body: RenameRiderIdIn, user: dict = Depends(require_recruiter)) -> dict:
    """Attach a real rider_id to a placeholder QSPEND row (or rename any
    rider_id, really). Updates rider_master + every reference in transactions
    so history is preserved. The new rider_id must not already exist for
    the same company."""
    new_rid = body.new_rider_id.strip()
    if not new_rid:
        raise HTTPException(400, "new_rider_id is required")
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT rider_id FROM rider_master WHERE person_id=? AND company=?",
            (body.person_id, body.company),
        ).fetchall()
        if not rows:
            raise HTTPException(404, f"Person {body.person_id} has no rider at {body.company}")
        # Pick which existing rider_id we're renaming.
        if body.current_rider_id:
            current = body.current_rider_id
            if current not in [r["rider_id"] for r in rows]:
                raise HTTPException(
                    404,
                    f"Rider {current!r} not found for person {body.person_id} at {body.company}",
                )
        elif len(rows) == 1:
            current = rows[0]["rider_id"]
        else:
            raise HTTPException(
                409,
                f"Person {body.person_id} has {len(rows)} rider_ids at "
                f"{body.company}; specify current_rider_id "
                f"(one of {[r['rider_id'] for r in rows]})",
            )
        if current == new_rid:
            return {"renamed": False, "reason": "Same value", "rider_id": new_rid}
        # Refuse if the target is already taken at this company.
        clash = conn.execute(
            "SELECT person_id FROM rider_master WHERE rider_id=? AND company=?",
            (new_rid, body.company),
        ).fetchone()
        if clash:
            raise HTTPException(
                409,
                f"rider_id {new_rid!r} already exists at {body.company} "
                f"(person {clash['person_id']}). Use Link Riders to merge instead.",
            )
        # One canonical, company-scoped list (db/references.py). The list
        # written out here covered four tables and missed salary_inputs, so
        # renaming a salary company's rider orphaned their attendance and pay
        # rows; it also left activity_log.entity_id pointing at the old id, so
        # the rider's own feed stopped resolving. Same drift as PERSON_REFS.
        rewrite_rider_id(conn, body.company, current, new_rid)
        record_activity(
            conn,
            user,
            "rider.rename",
            entity_type="rider",
            entity_id=f"{new_rid}@{body.company}",
            person_id=body.person_id,
            details={"from": current, "to": new_rid},
        )
        conn.commit()
    return {
        "renamed": True,
        "person_id": body.person_id,
        "company": body.company,
        "old_rider_id": current,
        "new_rider_id": new_rid,
    }


@router.post("/export")
def export_riders(
    company: str | None = None,
    hub: str | None = None,
    active: bool | None = None,
    body: ExportSelection = Body(default=ExportSelection()),
    _: dict = Depends(no_recruiter),  # no bulk data leaves with field staff
):
    """Riders as a styled .xlsx download. Honours the same filters as the
    list endpoint so the export matches the on-screen scope."""
    where, params = ["1=1"], []
    if company is not None:
        where.append("rm.company=?")
        params.append(company)
    if hub is not None:
        where.append("rm.hub=?")
        params.append(hub)
    if active is not None:
        where.append("rm.is_active=?")
        params.append(1 if active else 0)
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT {RIDER_OUT_SQL} "
            f"FROM rider_master rm "
            f"LEFT JOIN ev_assignments ea "
            f"  ON ea.person_id = rm.person_id AND ea.returned_date IS NULL "
            f"WHERE {' AND '.join(where)} ORDER BY rm.name, rm.company",
            params,
        ).fetchall()
    headers = [
        "Person ID",
        "Rider ID",
        "Company",
        "Name",
        "Hub",
        "Vehicle",
        "Account No",
        "IFSC",
        "Active",
    ]
    out = [
        (
            r["person_id"],
            r["rider_id"],
            r["company"],
            r["name"] or "",
            r["hub"] or "",
            r["vehicle"],
            r["account_no"] or "",
            r["ifsc"] or "",
            "yes" if r["is_active"] else "no",
        )
        for r in rows
        if body.ids is None or f"{r['rider_id']}|{r['company']}" in {str(x) for x in body.ids}
    ]
    return xlsx_response(
        filename_stem="riders",
        sheet_name="RIDERS",
        headers=headers,
        rows=out,
        left_align_cols=(4, 5, 7, 8),
    )


@router.get("", response_model=list[RiderOut])
def list_riders(
    response: Response,
    company: str | None = None,
    hub: str | None = None,
    active: bool | None = None,
    q: str | None = Query(None, description="matches name, rider id, phone or hub"),
    zone: str | None = Query(None, description="North | South | unassigned (by the rider's hub)"),
    mine: bool = Query(False, description="only riders the caller onboarded"),
    activity: str = Query(
        "all",
        pattern="^(all|working|idle)$",
        description="working | idle by the 12-day rule (payout/domain/worked.py)",
    ),
    recruited_by: str | None = Query(None, description="riders a given recruiter onboarded"),
    limit: int | None = Query(None, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
) -> list[RiderOut]:
    """List riders. The ``vehicle`` column is derived from whether the rider's
    person currently holds an open ev_assignment — ``EV`` when they do,
    ``BIKE`` otherwise — independent of whatever was set at rider creation.

    ``q`` searches name / rider id / phone / hub (case-insensitive, any
    part); ``limit`` + ``offset`` page through the result and the total
    before paging is sent as the ``X-Total-Count`` header — the recruiter
    app's search and sync use these."""
    where, params = ["1=1"], []
    if company is not None:
        where.append("rm.company=?")
        params.append(company)
    if hub is not None:
        where.append("rm.hub=?")
        params.append(hub)
    if active is not None:
        where.append("rm.is_active=?")
        params.append(1 if active else 0)
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        where.append(
            "(LOWER(rm.name) LIKE ? OR LOWER(rm.rider_id) LIKE ? OR LOWER(COALESCE(rm.mob_no,'')) "
            "LIKE ? OR LOWER(COALESCE(rm.hub,'')) LIKE ?)"
        )
        params += [needle, needle, needle, needle]
    if activity != "all":
        where.append(_ACTIVE if activity == "working" else f"NOT {_ACTIVE}")
    if mine:
        where.append("rm.recruited_by=?")
        params.append(user["email"])
    elif recruited_by:
        where.append("rm.recruited_by=?")
        params.append(recruited_by.strip().lower())
    z = zone_scope(user, zone)
    if z:
        if z == "unassigned":
            where.append("COALESCE(hz.zone, ru.zone) IS NULL")
        elif sees_placeholder_pool(user):
            # Their zone, plus the riders still carrying a placeholder id with
            # no zone to derive — see hubs.placeholder_pool_sql. Somebody has
            # to go and get the company's real id, and that job is not zoned.
            pool = placeholder_pool_sql("rm.rider_id", "COALESCE(hz.zone, ru.zone)")
            where.append(f"(LOWER(COALESCE(hz.zone, ru.zone))=? OR {pool})")
            params.append(z)
        else:
            where.append("LOWER(COALESCE(hz.zone, ru.zone))=?")
            params.append(z)
    page = ""
    page_params: list = []
    if limit is not None:
        page = " LIMIT ? OFFSET ?"
        page_params = [limit, offset]
    base = (
        "FROM rider_master rm "
        "LEFT JOIN ev_assignments ea ON ea.person_id = rm.person_id AND ea.returned_date IS NULL "
        "LEFT JOIN company_hubs hz ON hz.company = rm.company AND hz.hub = rm.hub "
        # Zone: the store's zone when it has one; otherwise the zone of the
        # recruiter who onboarded the rider (Blitz and other hub-less riders).
        "LEFT JOIN users ru ON ru.email = rm.recruited_by "
    )
    with get_connection() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) {base} WHERE {' AND '.join(where)}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT rm.rider_id, rm.company, rm.person_id, rm.name, rm.hub, "
            f"       CASE WHEN ea.assignment_id IS NOT NULL THEN 'EV' ELSE 'BIKE' END AS vehicle, "
            f"       rm.account_no, rm.account_name, rm.ifsc, rm.mob_no, rm.is_active, rm.salary, "
            f"       rm.recruited_by, rm.payment_model, COALESCE(hz.zone, ru.zone) AS zone, "
            f"       ({_ACTIVE}) AS working, {_LAST_WORKED} AS last_worked_on "
            f"{base} WHERE {' AND '.join(where)} ORDER BY rm.name, rm.company, rm.rider_id{page}",
            params + page_params,
        ).fetchall()
    response.headers["X-Total-Count"] = str(int(total))
    return [RiderOut(**_rider_dict(r)) for r in rows]


@router.patch("/{rider_id}", response_model=RiderOut)
def update_rider(
    rider_id: str,
    body: RiderPatch,
    company: str = Query(...),
    user: dict = Depends(require_recruiter),
) -> RiderOut:
    """Partially update a rider — only the fields you send are changed.

    ``new_rider_id`` / ``new_company`` rename the primary key; the change
    cascades to transactions, cod_holds and person_registry.deduction_*.
    IFSC and vehicle are uppercased; empty strings become NULL.
    """
    fields: dict = {}
    if body.name is not None:
        fields["name"] = body.name.strip() or None
    if body.hub is not None:
        fields["hub"] = body.hub.strip() or None
    if body.vehicle is not None:
        fields["vehicle"] = body.vehicle.strip().upper() or None
    if body.account_no is not None:
        fields["account_no"] = body.account_no.strip() or None
    if body.account_name is not None:
        # Sending "" clears it back to "same as the rider", which is the only
        # way to undo a holder name that was set by mistake.
        fields["account_name"] = body.account_name.strip() or None
    if body.ifsc is not None:
        fields["ifsc"] = body.ifsc.strip().upper() or None
    if body.mob_no is not None:
        fields["mob_no"] = body.mob_no.strip() or None
    if body.is_active is not None:
        fields["is_active"] = 1 if body.is_active else 0
    if body.recruited_by is not None:
        if user.get("role") == "recruiter":
            raise HTTPException(403, "Only admins reassign a rider to a recruiter")
        fields["recruited_by"] = body.recruited_by.strip().lower() or None
    if body.payment_model is not None:
        if user.get("role") == "recruiter":
            raise HTTPException(403, "Only admins set who pays a rider")
        from payout.domain.payment_model import VALID_MODELS

        pm = body.payment_model.strip().lower()
        if pm and pm not in VALID_MODELS:
            raise HTTPException(
                400, f"payment_model must be one of {', '.join(VALID_MODELS)} or blank"
            )  # noqa: E501
        fields["payment_model"] = pm or None
    if body.salary is not None:
        if user.get("role") == "recruiter":
            raise HTTPException(403, "Only admins set salaries")
        if body.salary < 0:
            raise HTTPException(400, "salary cannot be negative")
        fields["salary"] = to_paise(body.salary)

    new_rid = (body.new_rider_id or "").strip() or None
    new_co = (body.new_company or "").strip() or None

    if not fields and not new_rid and not new_co:
        raise HTTPException(400, "Nothing to update")

    with get_connection() as conn:
        existing = conn.execute(
            "SELECT * FROM rider_master WHERE rider_id=? AND company=?",
            (rider_id, company),
        ).fetchone()
        if not existing:
            raise HTTPException(404, "Rider not found")

        # If account_no is being changed, make sure we're not stealing it from
        # another person.
        if "account_no" in fields and fields["account_no"]:
            conflict = _account_owner_elsewhere(conn, fields["account_no"], existing["person_id"])
            if conflict:
                raise HTTPException(409, _conflict_message(conflict, "save"))

        # Plain-column updates first.
        if fields:
            sets = [f"{k}=?" for k in fields]
            params = list(fields.values()) + [rider_id, company]
            conn.execute(
                f"UPDATE rider_master SET {', '.join(sets)}, updated_at=datetime('now') "
                f"WHERE rider_id=? AND company=?",
                params,
            )

        # PK rename (rider_id and/or company).
        if new_rid or new_co:
            target_rid = new_rid or rider_id
            target_co = new_co or company
            if (
                new_co
                and not conn.execute(
                    "SELECT 1 FROM companies WHERE company_name=?", (target_co,)
                ).fetchone()
            ):
                raise HTTPException(400, f"Unknown company {target_co!r}")
            if (target_rid, target_co) != (rider_id, company):
                clash = conn.execute(
                    "SELECT person_id FROM rider_master WHERE rider_id=? AND company=?",
                    (target_rid, target_co),
                ).fetchone()
                if clash:
                    raise HTTPException(
                        409,
                        f"({target_rid}, {target_co}) already exists "
                        f"(person {clash['person_id']}). Use Link Riders to merge.",
                    )
                conn.execute(
                    "UPDATE rider_master SET rider_id=?, company=? WHERE rider_id=? AND company=?",
                    (target_rid, target_co, rider_id, company),
                )
                conn.execute(
                    "UPDATE transactions SET rider_id=?, company=? WHERE rider_id=? AND company=?",
                    (target_rid, target_co, rider_id, company),
                )
                conn.execute(
                    "UPDATE cod_holds SET rider_id=?, company=? WHERE rider_id=? AND company=?",
                    (target_rid, target_co, rider_id, company),
                )
                conn.execute(
                    "UPDATE person_registry SET deduction_rider_id=?, deduction_company=? "
                    "WHERE deduction_rider_id=? AND deduction_company=?",
                    (target_rid, target_co, rider_id, company),
                )
                rider_id, company = target_rid, target_co  # for the SELECT below

        row = conn.execute(
            # account_name was missing here while being perfectly writable
            # above, so saving any field answered with the holder name blanked
            # and a client that trusts the response — the app does, it folds it
            # straight into its cache — showed the account as the rider's own.
            "SELECT rider_id, company, person_id, name, hub, vehicle, account_no, account_name, "
            " ifsc, mob_no, is_active, salary, recruited_by, payment_model FROM rider_master "
            "WHERE rider_id=? AND company=?",
            (rider_id, company),
        ).fetchone()
        changed = diff_fields(
            dict(existing),
            dict(row),
            (
                "name",
                "hub",
                "vehicle",
                "account_no",
                "ifsc",
                "is_active",
                "salary",
                "recruited_by",
                "payment_model",
            ),  # noqa: E501
        )
        # The feed says a bank detail changed; it does not carry the number.
        # Every admin reads this log, and an account number in it is a copy of
        # the rider's banking details sitting somewhere nobody thinks to guard.
        for field in ("account_no", "ifsc"):
            if field in changed:
                changed[field] = ["changed", "changed"]
        if body.mob_no is not None:
            changed["mob_no"] = [existing["mob_no"], fields.get("mob_no")]
        if (existing["rider_id"], existing["company"]) != (row["rider_id"], row["company"]):
            changed["rider_id"] = [
                f"{existing['rider_id']}@{existing['company']}",
                f"{row['rider_id']}@{row['company']}",
            ]
        record_activity(
            conn,
            user,
            "rider.update",
            entity_type="rider",
            entity_id=f"{row['rider_id']}@{row['company']}",
            label=row["name"],
            person_id=row["person_id"],
            details={"changed": changed},
        )
        conn.commit()
    return RiderOut(**_rider_dict(row))


@router.delete("/{rider_id}")
def delete_rider(
    rider_id: str, company: str = Query(...), user: dict = Depends(require_admin)
) -> dict:
    """Delete one (rider_id, company) mapping.

    Only the workbook mapping goes — the person, their balances, transactions,
    COD history and EV assignments are all keyed by person_id and stay intact.
    If the deleted id was the person's deduction anchor, the anchor moves to
    one of their remaining rider ids (or clears when none remain). Payout
    workbooks carrying this rider_id will land as unknown riders afterwards —
    that's the point of deleting a bad id.

    (The audit middleware records who deleted what, as with every DELETE.)
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT person_id FROM rider_master WHERE rider_id=? AND company=?",
            (rider_id, company),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Rider not found")
        pid = row["person_id"]

        conn.execute("DELETE FROM rider_master WHERE rider_id=? AND company=?", (rider_id, company))

        remaining = conn.execute(
            "SELECT rider_id, company FROM rider_master WHERE person_id=? "
            "ORDER BY is_active DESC, updated_at DESC",
            (pid,),
        ).fetchall()

        # Re-anchor the deduction pointer if it referenced the deleted id.
        anchor = conn.execute(
            "SELECT deduction_rider_id, deduction_company FROM person_registry WHERE person_id=?",
            (pid,),
        ).fetchone()
        deduction_moved_to = None
        if (
            anchor
            and anchor["deduction_rider_id"] == rider_id
            and anchor["deduction_company"] == company
        ):
            if remaining:
                deduction_moved_to = {
                    "rider_id": remaining[0]["rider_id"],
                    "company": remaining[0]["company"],
                }
                conn.execute(
                    "UPDATE person_registry SET deduction_rider_id=?, deduction_company=? "
                    "WHERE person_id=?",
                    (remaining[0]["rider_id"], remaining[0]["company"], pid),
                )
            else:
                conn.execute(
                    "UPDATE person_registry SET deduction_rider_id=NULL, deduction_company=NULL "
                    "WHERE person_id=?",
                    (pid,),
                )
        record_activity(
            conn,
            user,
            "rider.delete",
            entity_type="rider",
            entity_id=f"{rider_id}@{company}",
            person_id=pid,
            details={"remaining_rider_ids": len(remaining)},
        )
        conn.commit()
    return {
        "deleted": {"rider_id": rider_id, "company": company},
        "person_id": pid,
        "remaining_rider_ids": len(remaining),
        "deduction_moved_to": deduction_moved_to,
    }


@router.get("/active")
def active_riders(
    company: str | None = None,
    include_inactive_companies: bool = False,
    user: dict = Depends(get_current_user),
) -> dict:
    """Active riders: exactly the rider ids that were in their own company's
    most recent payout, company by company.

    "Most recent payout" is the company's last committed run in
    ``company_cycles`` (ad-hoc surge runs never write there, so they do not
    count). A rider id is listed under that company when the run paid it — a
    PAYOUT row for that company and cycle. Each company is judged on its own
    last run, so a company that has not been run for three weeks still shows
    the riders of that run rather than nobody.

    Companies the office has switched off are left out unless
    ``include_inactive_companies``. Recruiters get the same list without the
    payout amounts.
    """
    is_recruiter = user.get("role") == "recruiter"
    with get_connection() as conn:
        last = conn.execute(
            "SELECT cc.company, cc.cycle_start, cc.cycle_end, cc.processed_at "
            "FROM company_cycles cc "
            # INNER: a company that no longer exists (Kaptan and Nykaa, folded
            # into Blitz) keeps its old cycles, and its last one must not be
            # counted as anybody's current payout.
            "JOIN companies c ON c.company_name = cc.company "
            "WHERE cc.id = (SELECT _x.id FROM company_cycles _x "
            "               WHERE _x.company = cc.company "
            "               ORDER BY _x.cycle_end DESC, _x.cycle_start DESC, _x.id DESC LIMIT 1) "
            + ("" if include_inactive_companies else "AND COALESCE(c.is_active, 1) = 1 ")
            + "ORDER BY cc.company"
        ).fetchall()
        companies = []
        riders = []
        for lc in last:
            if company and lc["company"] != company:
                continue
            rows = conn.execute(
                "SELECT t.rider_id, t.person_id, SUM(t.amount) AS payout, "
                "       MAX(rm.name) AS rider_name, MAX(pr.display_name) AS display_name, "
                "       MAX(rm.hub) AS hub, MAX(rm.mob_no) AS mob_no, "
                "       MAX(rm.is_active) AS id_active, "
                "       (SELECT a.ev_id FROM ev_assignments a "
                "         WHERE a.person_id = t.person_id AND a.returned_date IS NULL "
                "         ORDER BY a.assignment_id DESC LIMIT 1) AS ev_id "
                # reporting_transactions: duplicate windows dropped and
                # corrected cycle dates applied, so a run whose dates were
                # repaired still finds its payouts. Matched by the cycle the
                # payout row falls in, not by its exact dates.
                "FROM reporting_transactions t "
                "LEFT JOIN rider_master rm ON rm.rider_id = t.rider_id AND rm.company = t.company "
                "LEFT JOIN person_registry pr ON pr.person_id = t.person_id "
                "WHERE t.company = ? AND t.cycle_end >= ? AND t.cycle_end <= ? "
                "  AND t.event_type = 'PAYOUT' "
                "GROUP BY t.rider_id, t.person_id "
                "ORDER BY MAX(pr.display_name), t.rider_id",
                (lc["company"], lc["cycle_start"], lc["cycle_end"]),
            ).fetchall()
            companies.append(
                {
                    "company": lc["company"],
                    "cycle_start": lc["cycle_start"],
                    "cycle_end": lc["cycle_end"],
                    "processed_at": lc["processed_at"],
                    "riders": len(rows),
                }
            )
            for r in rows:
                item = {
                    "company": lc["company"],
                    "cycle_start": lc["cycle_start"],
                    "cycle_end": lc["cycle_end"],
                    "rider_id": r["rider_id"],
                    "person_id": r["person_id"],
                    "name": r["display_name"] or r["rider_name"] or "",
                    "hub": r["hub"],
                    "mob_no": r["mob_no"],
                    "ev_id": r["ev_id"],
                    # The id may have been switched off since the payout ran.
                    "id_active": bool(r["id_active"]) if r["id_active"] is not None else None,
                }
                if not is_recruiter:
                    item["payout"] = int(r["payout"] or 0)
                riders.append(item)
    return {
        "companies": companies,
        "riders": riders,
        "people": len({r["person_id"] for r in riders if r["person_id"] is not None}),
    }


@router.get("/duplicate-check")
def duplicate_check(
    name: str = Query(..., min_length=1),
    mob_no: str | None = None,
    account_no: str | None = None,
    aadhaar_no: str | None = None,
    pan_no: str | None = None,
    _: dict = Depends(require_recruiter),
) -> dict:
    """Who already on file looks like this person — asked while the form is
    still open, before anything is created.

    The hard stop in ``create_rider`` is the backstop; this is the part that
    actually helps, because it answers at the moment the recruiter can still
    look at the man in front of him and ask whether he has been here before.
    ``strong`` hits will be refused on submit, ``strong=false`` ones will not.

    Declared above ``GET /{rider_id}`` on purpose — that route would otherwise
    swallow this path and try to look up a rider called "duplicate-check".
    """
    with get_connection() as conn:
        hits = find_duplicate_people(
            conn,
            name,
            phones=[mob_no],
            accounts=[account_no],
            aadhaar=aadhaar_no,
            pan=pan_no,
        )
    return {"matches": hits, "blocking": any(h["strong"] for h in hits)}


@router.get("/{rider_id}", response_model=RiderOut)
def get_rider(
    rider_id: str, company: str = Query(...), _: dict = Depends(get_current_user)
) -> RiderOut:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT rider_id, company, person_id, name, hub, vehicle, account_no, account_name, "
            "ifsc, is_active "
            "FROM rider_master WHERE rider_id=? AND company=?",
            (rider_id, company),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Rider not found")
    return RiderOut(**_rider_dict(row))


@router.post("", response_model=RiderOut, status_code=201)
def create_rider(body: RiderIn, user: dict = Depends(require_recruiter)) -> RiderOut:
    """Create a rider. ``rider_id`` is optional — when blank we assign a
    placeholder (``QSPEND<NNNN>`` scoped per company). When ``person_id`` is
    supplied the new rider_master row is attached to that existing person —
    used when adding a person to a second company. Duplicate detection
    on (name, company) and (account_no, company) is skipped when person_id
    is explicit, because attaching to a known person is the intent."""
    with get_connection() as conn:
        # Cross-company, before the per-company check below. Suman Mondal was
        # the office's rider at Jiffy and the recruiter's at Myntra, so the
        # per-company check never saw a second copy of him — it cannot, by
        # construction. A phone number is a person, not a company's rider.
        strong: list[dict] = []
        if body.person_id is None:
            hits = find_duplicate_people(
                conn,
                body.name,
                phones=[body.mob_no],
                accounts=[body.account_no],
                aadhaar=body.aadhaar_no,
                pan=body.pan_no,
            )
            strong = [h for h in hits if h["strong"]]
            if strong and not body.confirm_new_person:
                h = strong[0]
                raise HTTPException(
                    409,
                    f"This looks like #{h['person_id']} {h['display_name']}, who is already "
                    f"on file ({h['evidence']}; {', '.join(h['rider_ids']) or 'no rider id'}). "
                    f"If it is the same man, add this company from his profile instead of "
                    f"creating him again. If it really is somebody else, the office can "
                    f"override it.",
                )
        if body.person_id is None:
            existing = _find_existing_rider(conn, body.name, body.company, body.account_no)
            if existing and body.allow_duplicate_name:
                # Only a NAME match may be waved through; an account match
                # is the same bank account and stays a hard stop.
                same_account = bool(
                    body.account_no
                    and str(body.account_no).strip()
                    and conn.execute(
                        "SELECT 1 FROM rider_master WHERE company=? AND account_no=? "
                        "AND account_no <> ''",
                        (body.company, str(body.account_no).strip()),
                    ).fetchone()
                )
                if not same_account:
                    existing = None
            if existing:
                raise HTTPException(
                    409,
                    f"{body.name!r} already exists at {body.company} "
                    f"(rider_id={existing['rider_id']}). "
                    f"Use 'Link Riders' to merge if this is the same person, "
                    f"or add anyway to create a separate rider with this name.",
                )
        # Optional identity numbers ride along; validated before anything is written.
        from payout.domain.identity import normalize_aadhaar, normalize_pan

        try:
            aadhaar = normalize_aadhaar(body.aadhaar_no)
            pan = normalize_pan(body.pan_no)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        for col, val, label in (("aadhaar_no", aadhaar, "Aadhaar"), ("pan_no", pan, "PAN")):
            if not val:
                continue
            other = conn.execute(
                f"SELECT person_id, display_name FROM person_registry WHERE {col}=?", (val,)
            ).fetchone()
            if other and other["person_id"] != body.person_id:
                raise HTTPException(
                    409,
                    f"That {label} is already on #{other['person_id']} {other['display_name']}. "
                    "Same person? Add them to this company from their profile instead.",
                )
        # Adding a second rider id to a known person: bank account, IFSC and
        # phone are the person's, not the company's — copy whatever was left
        # blank from their latest rider row and say so in the response.
        account_no, ifsc, mob_no = body.account_no, body.ifsc, body.mob_no
        account_name = body.account_name
        copied_from: dict | None = None
        if body.person_id is not None:
            src = conn.execute(
                "SELECT rider_id, company, account_no, account_name, ifsc, mob_no "
                "FROM rider_master "
                "WHERE person_id=? ORDER BY is_active DESC, created_at DESC, rider_id DESC LIMIT 1",
                (body.person_id,),
            ).fetchone()
            if src:
                fields = []
                if not (account_no or "").strip() and src["account_no"]:
                    account_no, fields = src["account_no"], [*fields, "account_no"]
                if not (ifsc or "").strip() and src["ifsc"]:
                    ifsc, fields = src["ifsc"], [*fields, "ifsc"]
                if not (mob_no or "").strip() and src["mob_no"]:
                    mob_no, fields = src["mob_no"], [*fields, "mob_no"]
                # The account is the person's, so whose name it is in travels
                # with it. Only when it was actually set on the other row: a
                # NULL there means "the rider's own name", which is already
                # what a NULL here means.
                if not (account_name or "").strip() and src["account_name"]:
                    account_name, fields = src["account_name"], [*fields, "account_name"]
                if fields:
                    copied_from = {"from": f"{src['rider_id']}@{src['company']}", "fields": fields}
        _, rider_id, person_id = _insert_rider_into_db(
            conn,
            rider_id=body.rider_id,
            company=body.company,
            name=body.name,
            hub=body.hub,
            vehicle=body.vehicle,
            account_no=account_no,
            ifsc=ifsc,
            mob_no=mob_no,
            person_id=body.person_id,
            recruited_by=user.get("email"),
            account_name=account_name,
        )
        if aadhaar or pan:
            conn.execute(
                "UPDATE person_registry SET aadhaar_no=COALESCE(?, aadhaar_no), "
                "pan_no=COALESCE(?, pan_no) WHERE person_id=?",
                (aadhaar, pan, person_id),
            )
        pm = (body.payment_model or "").strip().lower() or None
        if pm:
            # Set at onboarding by whoever adds the id (a recruiter adding a
            # Zomato Flat / Salary / Commission id); changing it later is an
            # admin's job (PATCH). The activity log below records the choice.
            from payout.domain.payment_model import VALID_MODELS

            if pm not in VALID_MODELS:
                raise HTTPException(
                    400, f"payment_model must be one of {', '.join(VALID_MODELS)} or blank"
                )
            conn.execute(
                "UPDATE rider_master SET payment_model=? WHERE rider_id=? AND company=?",
                (pm, rider_id, body.company),
            )
        referral = None
        if body.referred_by_person_id is not None:
            try:
                referral = create_referral(
                    conn,
                    new_person_id=person_id,
                    referrer_person_id=body.referred_by_person_id,
                    company=body.company,
                    created_by=user.get("email") or "",
                )
            except ReferralError as exc:
                raise HTTPException(400, str(exc)) from exc
        record_activity(
            conn,
            user,
            "rider.link" if body.person_id is not None else "rider.create",
            entity_type="rider",
            entity_id=f"{rider_id}@{body.company}",
            label=body.name,
            person_id=person_id,
            details={
                "hub": body.hub,
                "vehicle": body.vehicle,
                # Whether bank details were supplied, never what they are.
                "bank_details": bool(account_no or ifsc),
                "mob_no": mob_no,
                "copied_from": copied_from,
                "placeholder": rider_id.startswith(PLACEHOLDER_PREFIX),
                "referred_by": referral["referrer_name"] if referral else None,
                "payment_model": pm,
            },
        )
        conn.commit()
    return RiderOut(
        rider_id=rider_id,
        company=body.company,
        person_id=person_id,
        name=body.name,
        hub=body.hub,
        vehicle=body.vehicle,
        account_no=account_no,
        account_name=account_name,
        ifsc=ifsc,
        mob_no=mob_no,
        copied_from=copied_from,
        is_active=True,
        recruited_by=user.get("email"),
        referred_by=referral["referrer_name"] if referral else None,
        payment_model=pm,
    )


@router.post("/bulk")
def bulk_create_riders(
    file: UploadFile = File(...),
    commit: bool = Query(False, description="Set true to actually write"),
    _: dict = Depends(require_admin),
) -> dict:
    """Bulk-add riders from an Excel file. Columns accepted:

      rider_id | company | name | hub | vehicle | account_no | ifsc

    All except company + name are optional; rider_id blank → auto placeholder.
    Rows that match an existing (name, company) or (account_no, company) are
    skipped and reported. Unknown companies are skipped. Whole import is one
    transaction — if anything raises, nothing is written.
    """
    data = file.file.read()
    try:
        df = pd.read_excel(BytesIO(data))
    except Exception as exc:
        raise HTTPException(400, f"Could not read Excel: {exc}") from exc
    df.columns = [str(c).strip() for c in df.columns]
    cols = {
        "rid": match_column(df.columns, "rider_id", "rider id", "riderid"),
        "co": match_column(df.columns, "company"),
        "name": match_column(df.columns, "rider_name", "rider name", "name"),
        "hub": match_column(df.columns, "hub"),
        "veh": match_column(df.columns, "vehicle", "vehicle type"),
        "acc": match_column(df.columns, "account_no", "account no", "acc_no", "account number"),
        "ifsc": match_column(df.columns, "ifsc", "ifsc code"),
    }
    if not cols["co"] or not cols["name"]:
        raise HTTPException(
            400,
            f"Bulk upload needs at least 'company' + 'name' columns. Found {list(df.columns)}",
        )

    def cell(row, key):
        col = cols[key]
        if not col:
            return None
        v = row.get(col)
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        s = str(v).strip()
        return s if s and s.lower() != "nan" else None

    created: list[dict] = []
    duplicates: list[dict] = []
    skipped: list[dict] = []
    errors: list[str] = []

    with get_connection() as conn:
        known_co = {r["company_name"] for r in conn.execute("SELECT company_name FROM companies")}
        for i, row in df.iterrows():
            line = int(i) + 2  # 1-based + header
            name = cell(row, "name")
            co = cell(row, "co")
            if not name or not co:
                skipped.append({"line": line, "reason": "missing name or company"})
                continue
            if co not in known_co:
                skipped.append({"line": line, "reason": f"unknown company {co!r}"})
                continue
            existing = _find_existing_rider(conn, name, co, cell(row, "acc"))
            if existing:
                duplicates.append(
                    {
                        "line": line,
                        "name": name,
                        "company": co,
                        "existing_rider_id": existing["rider_id"],
                    }
                )
                continue
            try:
                _, rid, pid = _insert_rider_into_db(
                    conn,
                    rider_id=cell(row, "rid"),
                    company=co,
                    name=name,
                    hub=cell(row, "hub"),
                    vehicle=cell(row, "veh"),
                    account_no=cell(row, "acc"),
                    ifsc=cell(row, "ifsc"),
                )
                created.append(
                    {
                        "line": line,
                        "rider_id": rid,
                        "company": co,
                        "name": name,
                        "person_id": pid,
                    }
                )
            except HTTPException as e:
                errors.append(f"line {line}: {e.detail}")
        if commit and not errors:
            conn.commit()
        else:
            conn.rollback()
    return {
        "committed": commit and not errors,
        "summary": {
            "would_create": len(created),
            "duplicates": len(duplicates),
            "skipped": len(skipped),
            "errors": len(errors),
        },
        "created": created,
        "duplicates": duplicates,
        "skipped": skipped,
        "errors": errors,
    }


_UPDATABLE = ("name", "hub", "vehicle", "account_no", "ifsc", "is_active")

_TRUE = {"1", "y", "yes", "true", "t", "active", "on"}
_FALSE = {"0", "n", "no", "false", "f", "inactive", "off"}


def _as_flag(value: str) -> int | None:
    """A spreadsheet cell as 1, 0, or None when it is neither.

    Offices write "Yes", "ACTIVE", "n" and "0" in the same column, so all of
    them are accepted. Anything else returns None and the caller reports the
    line rather than guessing — guessing wrong here silently keeps charging
    somebody rent."""
    v = (value or "").strip().lower()
    return 1 if v in _TRUE else (0 if v in _FALSE else None)


@router.post("/bulk-update")
def bulk_update_riders(
    file: UploadFile = File(...),
    commit: bool = Query(False, description="Set true to actually write"),
    match_by: str = Query(
        "rider_id+company",
        description="Either 'rider_id+company' or 'account_no+company'.",
    ),
    _: dict = Depends(require_admin),
) -> dict:
    """Bulk-update existing rider details from an Excel or CSV file.

    Required columns depend on ``match_by``:
      - rider_id+company (default): the file must have rider_id + company
      - account_no+company:         the file must have account_no + company

    Any subset of the updatable columns may be present and only non-blank
    cells are written — leaving a cell empty leaves the stored value alone.
    Updatable columns: name | hub | vehicle | account_no | ifsc | is_active

    ``is_active`` accepts yes/no, true/false, y/n, active/inactive or 1/0.
    Switching an id off is what stops a rider who left a company six months
    ago from being charged EV rent every time that company is processed — see
    the absent-rider loop in ``domain/engine.py``. It is a roster flag, not a
    deletion: the id, its history and its money all stay exactly where they
    are, and switching it back on restores it.

    Dry-run by default. Pass ``?commit=true`` to actually persist.
    """
    data = file.file.read()
    df = None
    name_lower = (file.filename or "").lower()
    try:
        if name_lower.endswith(".csv") or name_lower.endswith(".tsv"):
            sep = "\t" if name_lower.endswith(".tsv") else ","
            df = pd.read_csv(BytesIO(data), sep=sep, dtype=str, keep_default_na=False)
        else:
            df = pd.read_excel(BytesIO(data), dtype=str)
    except Exception as exc:
        raise HTTPException(400, f"Could not read file: {exc}") from exc

    df.columns = [str(c).strip() for c in df.columns]
    cols = {
        "rid": match_column(df.columns, "rider_id", "rider id", "riderid"),
        "co": match_column(df.columns, "company"),
        "name": match_column(df.columns, "rider_name", "rider name", "name"),
        "hub": match_column(df.columns, "hub"),
        "veh": match_column(df.columns, "vehicle", "vehicle type"),
        "acc": match_column(
            df.columns, "account_no", "account no", "acc_no", "account number", "a/c no", "ac no"
        ),
        "ifsc": match_column(df.columns, "ifsc", "ifsc code"),
        "active": match_column(df.columns, "is_active", "active", "status"),
    }
    if not cols["co"]:
        raise HTTPException(400, "Missing required 'company' column.")
    if match_by == "rider_id+company" and not cols["rid"]:
        raise HTTPException(400, "match_by=rider_id+company needs a 'rider_id' column.")
    if match_by == "account_no+company" and not cols["acc"]:
        raise HTTPException(400, "match_by=account_no+company needs an 'account_no' column.")
    if match_by not in ("rider_id+company", "account_no+company"):
        raise HTTPException(400, f"Unknown match_by={match_by!r}")

    def cell(row, key):
        col = cols[key]
        if not col:
            return None
        v = row.get(col)
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        s = str(v).strip()
        return s if s and s.lower() != "nan" else None

    updated: list[dict] = []
    unchanged: list[dict] = []
    not_found: list[dict] = []
    errors: list[str] = []

    with get_connection() as conn:
        for i, row in df.iterrows():
            line = int(i) + 2
            co = cell(row, "co")
            if not co:
                errors.append(f"line {line}: missing company")
                continue

            # Locate the rider row.
            if match_by == "rider_id+company":
                rid = cell(row, "rid")
                if not rid:
                    errors.append(f"line {line}: missing rider_id")
                    continue
                cur = conn.execute(
                    "SELECT * FROM rider_master WHERE rider_id=? AND company=?",
                    (rid, co),
                ).fetchone()
            else:
                acc = cell(row, "acc")
                cur = conn.execute(
                    "SELECT * FROM rider_master "
                    "WHERE account_no=? AND company=? AND account_no <> ''",
                    (acc, co),
                ).fetchone()
            if cur is None:
                not_found.append(
                    {"line": line, "company": co, "key": cell(row, "rid") or cell(row, "acc")}
                )
                continue

            patch: dict[str, str | int] = {}
            for field, key in (
                ("name", "name"),
                ("hub", "hub"),
                ("vehicle", "veh"),
                ("account_no", "acc"),
                ("ifsc", "ifsc"),
            ):
                v = cell(row, key)
                if v is not None and (cur[field] or "") != v:
                    if field == "ifsc":
                        v = v.upper()
                    patch[field] = v
            # is_active is the one boolean here, so it cannot ride the loop
            # above: that compares strings and would write the word "yes" into
            # an INTEGER column. An unreadable value is an error rather than a
            # silent no-op, because "inactive" quietly not applying is exactly
            # the failure this column exists to prevent.
            raw = cell(row, "active")
            if raw is not None:
                want = _as_flag(raw)
                if want is None:
                    errors.append(
                        f"line {line}: cannot read is_active={raw!r} — "
                        f"use yes/no, true/false, active/inactive or 1/0"
                    )
                    continue
                if int(cur["is_active"] or 0) != want:
                    patch["is_active"] = want
            if not patch:
                unchanged.append({"line": line, "rider_id": cur["rider_id"], "company": co})
                continue
            # Block account theft from another person.
            if "account_no" in patch and patch["account_no"]:
                conflict = _account_owner_elsewhere(conn, patch["account_no"], cur["person_id"])
                if conflict:
                    errors.append(f"line {line}: {_conflict_message(conflict, 'save')}")
                    continue
            sets = ", ".join(f"{f}=?" for f in patch)
            params = list(patch.values()) + [cur["rider_id"], co]
            conn.execute(
                f"UPDATE rider_master SET {sets} WHERE rider_id=? AND company=?",
                params,
            )
            updated.append(
                {
                    "line": line,
                    "rider_id": cur["rider_id"],
                    "company": co,
                    "fields": list(patch.keys()),
                    "values": patch,
                }
            )
        if commit and not errors:
            conn.commit()
        else:
            conn.rollback()

    return {
        "committed": commit and not errors,
        "match_by": match_by,
        "summary": {
            "would_update": len(updated),
            "unchanged": len(unchanged),
            "not_found": len(not_found),
            "errors": len(errors),
        },
        "updated": updated,
        "unchanged": unchanged,
        "not_found": not_found,
        "errors": errors,
    }


@router.post("/onboard-unknowns")
def onboard_unknowns(payload: dict, _: dict = Depends(require_admin)) -> dict:
    """Resolve a batch of unknown rider_ids surfaced by a payout preview.

    Body shape::

        {
          "company": "Spencer's",
          "rows": [
            {"rider_id": "8906377190",
             "action": "create",                  # default
             "name": "Bapan Singh", "hub": "NTS",
             "account_no": "123...", "ifsc": "SBI0...",
             "vehicle": "BIKE"},

            {"rider_id": "8906377155",
             "action": "link",
             "link_to_person_id": 224},           # OR:
            # "link_to_rider_id": "8906377101"    # any rider already in DB
          ]
        }

    All resolutions are written in one transaction so a single failure rolls
    back the lot. Returns counts + per-row results.
    """
    company = (payload.get("company") or "").strip()
    if not company:
        raise HTTPException(400, "company is required")
    rows = payload.get("rows") or []
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "rows must be a non-empty list")

    created: list[dict] = []
    linked: list[dict] = []
    errors: list[str] = []

    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM companies WHERE company_name=?", (company,)).fetchone():
            raise HTTPException(400, f"Unknown company {company!r}")

        for i, row in enumerate(rows, 1):
            rider_id = (row.get("rider_id") or "").strip()
            if not rider_id:
                errors.append(f"row {i}: rider_id missing")
                continue
            action = (row.get("action") or "create").strip().lower()

            if action == "link":
                pid = row.get("link_to_person_id")
                if not pid and row.get("link_to_rider_id"):
                    pr = conn.execute(
                        "SELECT person_id FROM rider_master WHERE rider_id=? LIMIT 1",
                        (row["link_to_rider_id"],),
                    ).fetchone()
                    if pr:
                        pid = pr["person_id"]
                if not pid:
                    errors.append(f"row {i} ({rider_id}): no link target found")
                    continue
                if not conn.execute(
                    "SELECT 1 FROM person_registry WHERE person_id=?", (pid,)
                ).fetchone():
                    errors.append(f"row {i} ({rider_id}): person {pid} not found")
                    continue
                # Pull display name from the existing person so the new
                # rider_master row carries a sane name.
                target = conn.execute(
                    "SELECT display_name FROM person_registry WHERE person_id=?", (pid,)
                ).fetchone()
                try:
                    _, new_rid, new_pid = _insert_rider_into_db(
                        conn,
                        rider_id=rider_id,
                        company=company,
                        name=row.get("name") or target["display_name"],
                        hub=row.get("hub"),
                        vehicle=row.get("vehicle") or "BIKE",
                        account_no=row.get("account_no"),
                        ifsc=(row.get("ifsc") or "").upper() or None,
                        person_id=int(pid),
                    )
                    linked.append({"rider_id": new_rid, "person_id": new_pid})
                except HTTPException as e:
                    errors.append(f"row {i} ({rider_id}): {e.detail}")
                continue

            # action == "create" — make a new person + rider
            name = (row.get("name") or "").strip()
            if not name:
                errors.append(f"row {i} ({rider_id}): name required for create")
                continue
            try:
                _, new_rid, new_pid = _insert_rider_into_db(
                    conn,
                    rider_id=rider_id,
                    company=company,
                    name=name,
                    hub=row.get("hub"),
                    vehicle=row.get("vehicle") or "BIKE",
                    account_no=row.get("account_no"),
                    ifsc=(row.get("ifsc") or "").upper() or None,
                )
                created.append({"rider_id": new_rid, "person_id": new_pid, "name": name})
            except HTTPException as e:
                errors.append(f"row {i} ({rider_id}): {e.detail}")

        if errors:
            conn.rollback()
        else:
            conn.commit()

    return {
        "committed": not errors,
        "summary": {
            "created": len(created),
            "linked": len(linked),
            "errors": len(errors),
        },
        "created": created,
        "linked": linked,
        "errors": errors,
    }
