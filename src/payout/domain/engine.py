"""Cycle orchestrator: process one company file end-to-end, atomically."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from payout.db import get_connection
from payout.domain.adjustments import post_adjustment
from payout.domain.arrears import (
    apply_settlement,
    get_cod_arrears,
    record_missed_rent,
    record_recovery,
)
from payout.domain.duplicates import (
    find_duplicate_people,
    norm_phone,
    people_with_phone,
    same_person,
)
from payout.domain.ev_daily import (
    attribute_recovery as _ev_attribute_recovery,
)
from payout.domain.ev_daily import (
    materialize_cycle_for_person as _ev_materialize_cycle,
)
from payout.domain.holds import (
    compute_holds,
    hub_names_from_file,
    learn_hub_names,
    load_hub_names,
    persist_holds,
)
from payout.domain.placeholders import is_placeholder, retire_placeholders
from payout.domain.referrals import pay_installments
from payout.domain.rent import advance_rent_charged_through, resolve_rent
from payout.money import to_rupees
from payout.parsers import parse_file


class CycleAlreadyCommitted(ValueError):
    """The (company, cycle_start, cycle_end) already has a committed run.

    Raised inside the engine's own transaction so two concurrent commits cannot
    both pass a read-then-write check in the HTTP layer. Pass ``force=True`` to
    re-run deliberately (holds are replaced; PAYOUT/RELEASE rows are appended
    again, which is why this needs to be explicit)."""


class UnreadablePayouts(ValueError):
    """The file has rider rows whose payout cell is not a number. A dry run
    reports them; a commit refuses until the file is fixed."""


@dataclass
class RiderOverride:
    waive_days: int = 0
    waive_all: bool = False
    rent_override: float | None = None
    force_hold: bool = False
    force_release: bool = False


@dataclass
class CycleOverrides:
    per_rider: dict = field(default_factory=dict)
    adjustments: list = field(default_factory=list)


@dataclass
class RiderResult:
    person_id: int
    rider_id: str
    name: str
    hub: str | None
    vehicle: str | None
    company: str
    ev_id: str | None
    model: str | None
    payout: float
    rent: float
    days: int
    arrears_recovered: float
    dues_cleared: float
    prev_balance: float
    released: float
    new_balance: float
    new_arrears: float
    cod_hold: float
    is_hold: bool
    remarks: str
    account_no: str | None
    ifsc: str | None
    # Rider's phone: the file's when it carries one, else the roster's.
    mob_no: str | None = None
    # Delivered/completed orders pulled straight from the company file when the
    # company config declares an orders_column. None when not available.
    orders: float | None = None
    # Referral instalments credited to this rider in this cycle (paise).
    referral_bonus: float = 0.0
    # Which referred rider(s) the bonus is for — the payout sheet's Notes.
    referral_note: str = ""


@dataclass
class InactiveRider:
    person_id: int
    name: str
    rider_ids: list
    ev_id: str | None
    model: str | None
    current_balance: float
    arrears_outstanding: float
    reason: str
    vehicle: str | None = None
    hub: str | None = None


@dataclass
class CycleResult:
    company: str
    cycle_start: date
    cycle_end: date
    pay_rows: list = field(default_factory=list)
    dues_rows: list = field(default_factory=list)
    hold_rows: list = field(default_factory=list)
    inactive_rows: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    unknown_ids: list = field(default_factory=list)
    # Each entry: {rider_id, name, hub, payout} — for the onboarding modal.
    unknown_riders: list = field(default_factory=list)
    # Riders present in the file whose payout cell could not be read. They are
    # neither paid nor treated as absent; a commit is refused while non-empty.
    unreadable_riders: list = field(default_factory=list)
    # Riders whose id was unknown for this company but matched the company
    # named in companies.rider_ids_shared_with, and were linked automatically.
    auto_linked: list = field(default_factory=list)
    # Roster hubs rewritten from the payout file this run:
    # {rider_id, name, old_hub, new_hub}. The company file is the authority on
    # where a rider works; the roster follows it.
    hub_updates: list = field(default_factory=list)
    phone_updates: list = field(default_factory=list)
    # Every rider id present in the payout sheet (known or not). The HOLD sheet
    # uses it to split COD riders into "in this payout" / "not in this payout".
    file_rider_ids: list = field(default_factory=list)
    # Referral instalments paid this cycle:
    # {referral_id, new_person_id, new_name, installment, amount, person_id, rider_id, name}
    referral_bonuses: list = field(default_factory=list)
    committed: bool = False
    totals: dict = field(default_factory=dict)


def _iso(d):
    return d.isoformat() if hasattr(d, "isoformat") else str(d)


def _txn(conn, **kw):
    conn.execute(
        "INSERT INTO transactions (person_id, rider_id, company, cycle_start, cycle_end, "
        "event_type, amount, balance_after, days, remarks, created_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            kw["person_id"],
            kw.get("rider_id", ""),
            kw.get("company", ""),
            _iso(kw["cycle_start"]),
            _iso(kw["cycle_end"]),
            kw["event_type"],
            kw["amount"],
            kw["balance_after"],
            kw.get("days"),
            kw.get("remarks", ""),
            kw.get("created_by", "engine"),
        ),
    )


def _id_sharing_companies(conn, company):
    """Companies that share a rider-id space with ``company``, either way round.

    ``companies.rider_ids_shared_with`` points one way — the borrower names the
    owner — but a shared id space is symmetric in practice: 31111 is the same
    rider whichever of the two sent the file. So this returns the company named
    by ``company`` (its owner) *and* every company that names ``company``
    (its borrowers).
    """
    rows = conn.execute(
        "SELECT company_name FROM companies WHERE is_active=1 AND ("
        "  rider_ids_shared_with = ? "
        "  OR company_name = (SELECT rider_ids_shared_with FROM companies "
        "                     WHERE company_name = ?)"
        ")",
        (company, company),
    ).fetchall()
    return [r["company_name"] for r in rows if r["company_name"] != company]


def _sync_phone(conn, rec, company, person, result):
    """Roster phone follows the payout file, like the hub does.

    Myntra's sheets carry each rider's phone; the office wants the roster — and
    so the recruiter app and the payout sheet — to show it without anybody
    typing it in. Only a clean ten-digit number from the file is written
    (the parser drops anything else), and only onto this rider id.

    A number already on file for a *different* person is not copied: a phone
    is what the engine links people by, and two people sharing one would make
    the next unknown id ambiguous. It is reported instead, for a human to look
    at.
    """
    new = (rec.mob_no or "").strip()
    old = (person.get("mob_no") or "").strip()
    if not new or norm_phone(new) == norm_phone(old):
        return
    # Who holds which phone, built once per run: a full roster scan per row
    # would be thousands of rows times thousands of riders on a first import.
    owners = getattr(result, "_phone_owners", None)
    if owners is None:
        owners = {}
        for r in conn.execute(
            "SELECT person_id, mob_no FROM rider_master WHERE mob_no IS NOT NULL AND mob_no <> ''"
        ).fetchall():
            d = norm_phone(r["mob_no"])
            if d:
                owners.setdefault(d, set()).add(int(r["person_id"]))
        result._phone_owners = owners
    digits = norm_phone(new)
    others = sorted(owners.get(digits, set()) - {int(person["person_id"])})
    if others:
        result.warnings.append(
            f"Rider {rec.rider_id}: phone {new} in the file is already on person "
            f"#{others[0]} — roster phone left as {old or 'blank'}"
        )
        return
    owners.setdefault(digits, set()).add(int(person["person_id"]))
    conn.execute(
        "UPDATE rider_master SET mob_no=?, updated_at=datetime('now') "
        "WHERE rider_id=? AND company=?",
        (new, rec.rider_id, company),
    )
    person["mob_no"] = new
    result.phone_updates.append(
        {"rider_id": rec.rider_id, "company": company, "old": old, "new": new}
    )


def _sync_hub(conn, rec, company, person, result):
    """Roster hub follows the payout file. Called for every known rider in the
    file; a no-op when the file has no hub column or it already matches.

    The hub also travels to the same rider id at any company sharing that id
    space. Blitz sends Kaptan and Nykaa either as two files or as one, and when
    it arrives combined the whole thing is processed under whichever name the
    operator picked. Without this, the store learned from that file would land
    on one brand's roster row and the sibling row would keep drifting — the
    same rider, at the same store, filed in two places disagreeing.

    It stops at the id-sharing pair. A rider's store at Shadowfax is a
    different place from their store at Kaptan, so an unrelated company's row
    is never touched, and the sibling row is only written when it is the same
    **person** — a shared id space should mean that, but the guard costs
    nothing and a wrong hub moves somebody to another recruiter's zone.
    """
    new_hub = (rec.hub or "").strip()
    old_hub = (person.get("hub") or "").strip()
    if not new_hub or new_hub == old_hub:
        return
    conn.execute(
        "UPDATE rider_master SET hub=?, updated_at=datetime('now') WHERE rider_id=? AND company=?",
        (new_hub, rec.rider_id, company),
    )
    person["hub"] = new_hub
    result.hub_updates.append(
        {
            "rider_id": rec.rider_id,
            "company": company,
            "name": person.get("name") or rec.name or "",
            "old_hub": old_hub,
            "new_hub": new_hub,
        }
    )
    for sibling in _id_sharing_companies(conn, company):
        row = conn.execute(
            "SELECT hub FROM rider_master WHERE rider_id=? AND company=? AND person_id=?",
            (rec.rider_id, sibling, person["person_id"]),
        ).fetchone()
        if row is None or (row["hub"] or "").strip() == new_hub:
            continue
        conn.execute(
            "UPDATE rider_master SET hub=?, updated_at=datetime('now') "
            "WHERE rider_id=? AND company=? AND person_id=?",
            (new_hub, rec.rider_id, sibling, person["person_id"]),
        )
        result.hub_updates.append(
            {
                "rider_id": rec.rider_id,
                "company": sibling,
                "name": person.get("name") or rec.name or "",
                "old_hub": (row["hub"] or "").strip(),
                "new_hub": new_hub,
            }
        )


def _warn_gap(result, rinfo, rider_id, company, cycle_start):
    """Surface gap catch-up so the operator sees why a cycle billed more days
    than it has (and knows about unbilled days it could NOT reach)."""
    if rinfo is None or not rinfo.has_ev:
        return
    if rinfo.catchup_days:
        result.warnings.append(
            f"Rent catch-up: {rider_id}@{company} had {rinfo.catchup_days} EV day(s) before "
            f"{_iso(cycle_start)} that no cycle ever billed (from {_iso(rinfo.rent_from)}); "
            f"billed in this cycle."
        )
    if rinfo.orphan_gap_days:
        result.warnings.append(
            f"Unbilled EV days: {rider_id}@{company} has {rinfo.orphan_gap_days} older day(s) "
            f"behind an already-billed stretch that this cycle cannot reach — record them "
            f"with the back-rent flow or `payout-manage unbilled-days`."
        )


def _lookup(conn, rider_id, company):
    row = conn.execute(
        # Vehicle is derived from EV-assignment status so it's consistent across
        # every rider_master row for the same person — EV when they currently
        # hold an open assignment, BIKE otherwise (default for anyone without
        # an explicit EV). Matches the riders-list endpoint.
        "SELECT rm.person_id, rm.name, rm.hub, "
        "       CASE WHEN ea.assignment_id IS NOT NULL THEN 'EV' ELSE 'BIKE' END "
        "         AS vehicle, "
        "       rm.account_no, rm.ifsc, rm.mob_no, "
        "       pr.deduction_company, pr.deduction_rider_id "
        "FROM rider_master rm "
        "JOIN person_registry pr ON pr.person_id = rm.person_id "
        "LEFT JOIN ev_assignments ea "
        "  ON ea.person_id = rm.person_id AND ea.returned_date IS NULL "
        "WHERE rm.rider_id=? AND rm.company=?",
        (rider_id, company),
    ).fetchone()
    return dict(row) if row else None


def _balance(conn, pid):
    r = conn.execute("SELECT current_balance FROM balances WHERE person_id=?", (pid,)).fetchone()
    return r["current_balance"] if r else 0.0


def _arrears_out(conn, pid):
    r = conn.execute("SELECT outstanding FROM ev_arrears WHERE person_id=?", (pid,)).fetchone()
    return r["outstanding"] if r else 0.0


def _set_balance(conn, pid, new_balance, cycle_end):
    conn.execute(
        "INSERT INTO balances (person_id, current_balance, last_updated) VALUES (?,?,?) "
        "ON CONFLICT(person_id) DO UPDATE SET current_balance=excluded.current_balance, "
        "last_updated=excluded.last_updated",
        (pid, new_balance, _iso(cycle_end)),
    )


def _get_pending_xc(conn, pid):
    """Return (amount, origin_company, origin_cycle_end) of the pending cross-
    company rent bucket. (0.0, None, None) if there's nothing pending."""
    r = conn.execute(
        "SELECT pending_xc_rent, xc_origin_company, xc_origin_cycle_end "
        "FROM balances WHERE person_id=?",
        (pid,),
    ).fetchone()
    if not r:
        return (0.0, None, None)
    return (
        float(r["pending_xc_rent"] or 0),
        r["xc_origin_company"],
        r["xc_origin_cycle_end"],
    )


def _set_pending_xc(conn, pid, amount, origin_company, origin_cycle_end=None):
    conn.execute(
        "INSERT INTO balances (person_id, current_balance, pending_xc_rent, "
        "xc_origin_company, xc_origin_cycle_end, last_updated) "
        "VALUES (?, 0, ?, ?, ?, date('now')) "
        "ON CONFLICT(person_id) DO UPDATE SET "
        "  pending_xc_rent=excluded.pending_xc_rent, "
        "  xc_origin_company=excluded.xc_origin_company, "
        "  xc_origin_cycle_end=excluded.xc_origin_cycle_end, "
        "  last_updated=excluded.last_updated",
        (pid, amount, origin_company, origin_cycle_end),
    )


def _is_multi_company(conn, pid):
    """True if the person has active rider_master rows at 2+ companies."""
    r = conn.execute(
        "SELECT COUNT(DISTINCT company) AS n FROM rider_master WHERE person_id=? AND is_active=1",
        (pid,),
    ).fetchone()
    return (r["n"] or 0) >= 2


def _mark_present(conn, pid, cycle_end):
    conn.execute(
        "INSERT INTO status_tracking (person_id, status, last_seen, ev_returned) "
        "VALUES (?, 'active', ?, 0) "
        "ON CONFLICT(person_id) DO UPDATE SET status='active', last_seen=excluded.last_seen",
        (pid, _iso(cycle_end)),
    )


def _ev_for(conn, pid):
    r = conn.execute(
        "SELECT a.ev_id, m.model_name FROM ev_assignments a "
        "JOIN ev_units u ON u.ev_id=a.ev_id JOIN ev_models m ON m.model_id=u.model_id "
        "WHERE a.person_id=? AND a.returned_date IS NULL",
        (pid,),
    ).fetchone()
    return (r["ev_id"], r["model_name"]) if r else (None, None)


def _vehicle_for(conn, pid, company):
    """Derived vehicle: EV if the person has any open EV assignment, BIKE
    otherwise. The ``company`` argument is unused now but kept for callers."""
    del company  # signature-stable, derivation is per-person
    r = conn.execute(
        "SELECT 1 FROM ev_assignments WHERE person_id=? AND returned_date IS NULL LIMIT 1",
        (pid,),
    ).fetchone()
    return "EV" if r else "BIKE"


def _ever_returned_ev(conn, pid):
    """True if the person has at least one CLOSED EV assignment — an ex-EV
    holder. Distinguishes riders whose debt should go dormant from pure
    bike riders whose dues clear normally from the next payout."""
    r = conn.execute(
        "SELECT 1 FROM ev_assignments WHERE person_id=? AND returned_date IS NOT NULL LIMIT 1",
        (pid,),
    ).fetchone()
    return r is not None


def _adhoc_digest(company, parsed) -> str:
    """Identity of an ad-hoc file: who is being paid, and how much.

    Deliberately not a hash of the bytes. The same payment re-exported from a
    spreadsheet is a different file and the same money; what must not happen
    twice is the payment, so the digest is built from the thing that would be
    paid twice.
    """
    import hashlib

    body = "|".join(
        f"{r.rider_id}:{int(round(r.payout))}"
        for r in sorted(parsed.records, key=lambda r: (r.rider_id, r.payout))
    )
    return hashlib.sha256(f"{company}\n{body}".encode()).hexdigest()


def _shared_rider_source(conn, company):
    """Company whose rider ids this company reuses (companies.rider_ids_shared_with)."""
    row = conn.execute(
        "SELECT rider_ids_shared_with FROM companies WHERE company_name=?", (company,)
    ).fetchone()
    src = row["rider_ids_shared_with"] if row else None
    return (src or "").strip() or None


def _link_by_phone(conn, rider_id, company, phone, name):
    """Attach a real company id to somebody the office already has, by phone.

    The case this exists for, seen on a Myntra run in September 2026: a
    recruiter onboards a rider in the field before the company has issued an
    id, so the rider goes on the books under a ``QSPEND`` placeholder. Weeks
    later the company's payout file arrives carrying that rider's real id. The
    id is unknown, so the operator is asked to onboard them — and does, because
    the modal shows a name and a payout and nothing to say this person is
    already on file. The result was 17 "new" riders and 16 existing ones
    falling inactive on one run: the same people, twice.

    A phone number is the only field in a payout file that survives a change of
    rider id, so it is what the match is made on.

    Four things have to be true before this links anything, because getting it
    wrong attaches one rider's money to another:

    * the phone resolves to **exactly one** person — a shared handset is
      common enough that two candidates means stop and let a human decide;
    * that person has **no real id at this company already** — they may
      legitimately hold two, but a second one should be created deliberately,
      not inferred;
    * the person is not already in this same file under another id;
    * the file's name, when it has one, is **not obviously somebody else** —
      a phone typed into the wrong row should not hand over a payout.

    Returns the linked person row, or None. Every link is reported in
    ``result.auto_linked`` and is visible in the preview before anybody
    commits, which is the real safety net: this proposes, the operator agrees.
    """
    digits = norm_phone(phone)
    if not digits:
        return None
    people = conn.execute(
        "SELECT DISTINCT rm.person_id, pr.display_name "
        "FROM rider_master rm JOIN person_registry pr ON pr.person_id = rm.person_id "
        "WHERE rm.mob_no IS NOT NULL AND rm.mob_no <> ''",
    ).fetchall()
    # Matching is done here rather than in SQL because a phone is stored as the
    # office typed it — +91 prefixes, spaces, hyphens — and only the last ten
    # digits are comparable. A LIKE would miss half of them.
    hits = []
    for r in people:
        got = conn.execute(
            "SELECT mob_no FROM rider_master WHERE person_id=? AND mob_no IS NOT NULL",
            (r["person_id"],),
        ).fetchall()
        if any(norm_phone(g["mob_no"]) == digits for g in got):
            hits.append(r)
    if len(hits) != 1:
        return None
    person_id = int(hits[0]["person_id"])

    here = conn.execute(
        "SELECT rider_id FROM rider_master WHERE person_id=? AND company=?",
        (person_id, company),
    ).fetchall()
    if any(not is_placeholder(h["rider_id"]) for h in here):
        return None  # already has a real id here; a second one is a decision

    known = (hits[0]["display_name"] or "").strip()
    if name and known and not same_person(name, known):
        return None

    src = conn.execute(
        "SELECT name, hub, vehicle, account_no, ifsc, mob_no, email FROM rider_master "
        "WHERE person_id=? ORDER BY is_active DESC, updated_at DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    conn.execute(
        "INSERT OR IGNORE INTO rider_master "
        "(rider_id, company, person_id, name, hub, vehicle, account_no, ifsc, mob_no, email, "
        " is_active) VALUES (?,?,?,?,?,?,?,?,?,?,1)",
        (
            rider_id,
            company,
            person_id,
            (src["name"] if src else None) or name,
            src["hub"] if src else None,
            src["vehicle"] if src else None,
            src["account_no"] if src else None,
            src["ifsc"] if src else None,
            (src["mob_no"] if src else None) or phone,
            src["email"] if src else None,
        ),
    )
    # The placeholder has done its job the moment the real id exists.
    retired = retire_placeholders(conn, person_id, company, rider_id)
    return {"person_id": person_id, "name": hits[0]["display_name"], "retired": retired}


def _auto_link_rider(conn, rider_id, company, source_company):
    """Create the (rider_id, company) roster row from the same id at
    ``source_company``, pointing at the same person. Returns the source row or
    None when the id is unknown there too."""
    src = conn.execute(
        "SELECT person_id, name, hub, vehicle, account_no, ifsc, mob_no, email "
        "FROM rider_master WHERE rider_id=? AND company=?",
        (rider_id, source_company),
    ).fetchone()
    if not src:
        return None
    conn.execute(
        "INSERT OR IGNORE INTO rider_master "
        "(rider_id, company, person_id, name, hub, vehicle, account_no, ifsc, mob_no, email, "
        " is_active) VALUES (?,?,?,?,?,?,?,?,?,?,1)",
        (
            rider_id,
            company,
            src["person_id"],
            src["name"],
            src["hub"],
            src["vehicle"],
            src["account_no"],
            src["ifsc"],
            src["mob_no"],
            src["email"],
        ),
    )
    return src


def process_cycle(
    company,
    cycle_start,
    cycle_end,
    file_bytes=None,
    *,
    overrides=None,
    created_by="engine",
    commit=True,
    force=False,
    parsed=None,
    ad_hoc=False,
    label=None,
    before_commit=None,
    save_output=None,
) -> CycleResult:
    """Run one company cycle. Input is either ``file_bytes`` (the company's
    payout file, read through its parser config) or a ready ``ParseResult``
    (``parsed`` — how per-order companies get in: the route builds the records
    from typed order counts × the company's rate; there is no file).

    ``ad_hoc`` runs a payment that is **not** a cycle. Companies hitting a
    surge hire riders from outside for a day or three and pay them separately;
    the office receives a file for money already agreed and simply has to put
    it through the books. Four things are switched off, and each one would do
    real damage if it were not:

    * **No rent.** Surge riders are not on our EVs, and a regular rider picking
      up extra days must not be billed a second week.
    * **No meter.** ``rent_charged_through`` does not move, so the normal cycle
      still bills every day it should. Advancing it here would silently gift a
      week of rent to whoever happened to appear in an ad-hoc file.
    * **No absence pass.** This is the one that matters. A normal cycle treats
      every EV holder missing from the file as absent and charges arrears — on
      an ad-hoc file of five surge riders that would fall on the entire roster.
    * **No cycle row.** ``company_cycles`` is untouched, so the week does not
      read as paid and the next normal run behaves as if this never happened.

    Arrears and prior dues are still recovered: this is real money reaching a
    real person, and if they owe us, it settles like any other payment.
    """
    overrides = overrides or CycleOverrides()
    if parsed is None:
        if file_bytes is None:
            raise ValueError("process_cycle needs file_bytes or parsed")
        parsed = parse_file(company, file_bytes)
    result = CycleResult(
        company=company,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
        warnings=list(parsed.warnings),
    )

    conn = get_connection()
    try:
        if commit and ad_hoc:
            # An ad-hoc run owns no cycle, so company_cycles cannot be the
            # re-commit guard. Its identity is the file itself: the same
            # company paying the same riders the same amounts is a repeat, and
            # the unique index refuses it inside this transaction rather than
            # after the money has gone out twice.
            digest = _adhoc_digest(company, parsed)
            paid = sum(r.payout for r in parsed.records)
            if force:
                conn.execute(
                    "DELETE FROM adhoc_runs WHERE company=? AND file_digest=?", (company, digest)
                )
            try:
                adhoc_claim = conn.execute(
                    "INSERT INTO adhoc_runs (company, ran_on, label, file_digest, riders, "
                    "total_paid, created_by) VALUES (?,?,?,?,?,?,?)",
                    (
                        company,
                        _iso(cycle_end),
                        (label or "").strip() or None,
                        digest,
                        len(parsed.records),
                        int(round(paid)),
                        created_by,
                    ),
                )
                run_id = adhoc_claim.lastrowid
            except Exception as exc:  # unique index → already processed
                raise CycleAlreadyCommitted(
                    f"This exact ad-hoc file has already been processed for {company} "
                    f"({len(parsed.records)} riders, {to_rupees(paid):,.0f}). "
                    "Open Operate → Processed payouts to download its record."
                ) from exc
        elif commit:
            # Re-commit guard, inside THIS transaction. A committed cycle owns
            # exactly one company_cycles row; claim it first so a concurrent
            # commit of the same cycle fails on the primary key instead of both
            # runs passing a check made in a separate connection.
            dup = conn.execute(
                "SELECT id FROM company_cycles WHERE company=? AND cycle_start=? AND cycle_end=?",
                (company, _iso(cycle_start), _iso(cycle_end)),
            ).fetchone()
            if dup and not force:
                raise CycleAlreadyCommitted(
                    f"{company} {_iso(cycle_start)}..{_iso(cycle_end)} has already been "
                    "committed. Open Operate → Processed payouts to download its record."
                )
            if not dup:
                cycle_claim = conn.execute(
                    "INSERT INTO company_cycles (company, cycle_start, cycle_end, "
                    "week_bucket, processed_by) VALUES (?,?,?,?,?)",
                    (company, _iso(cycle_start), _iso(cycle_end), "", created_by),
                )
                run_id = cycle_claim.lastrowid
            else:
                run_id = dup["id"]

        # Hub codes: what this file teaches (store_ids → store_names) plus what
        # earlier files taught, so COD rows — which only state the code — get
        # a hub name. The file's own pairs win over remembered ones.
        file_hubs = hub_names_from_file(parsed)
        learn_hub_names(conn, company, file_hubs)
        hub_names = {**load_hub_names(conn, company), **file_hubs}
        holds = compute_holds(parsed, hub_names=hub_names)
        persist_holds(conn, company, cycle_start, cycle_end, holds)

        shared_from = _shared_rider_source(conn, company)
        present_persons = {}
        for rec in parsed.records:
            p = _lookup(conn, rec.rider_id, company)
            if not p and shared_from:  # noqa: SIM102
                # e.g. Nykaa pays Blitz riders under their Blitz ids: adopt the
                # roster row rather than asking the operator to onboard someone
                # who already exists.
                if _auto_link_rider(conn, rec.rider_id, company, shared_from):
                    p = _lookup(conn, rec.rider_id, company)
                    if p:
                        result.auto_linked.append(
                            {
                                "rider_id": rec.rider_id,
                                "person_id": p["person_id"],
                                "name": p["name"],
                                "linked_from": shared_from,
                            }
                        )
                        result.warnings.append(
                            f"Rider {rec.rider_id} linked to {p['name']} (same id at {shared_from})"
                        )
            if not p:
                # Before calling them unknown: is this somebody we already have
                # under a placeholder, whose real id has just arrived? The
                # phone says so when the file carries one.
                linked = _link_by_phone(conn, rec.rider_id, company, rec.mob_no, rec.name)
                if linked:
                    p = _lookup(conn, rec.rider_id, company)
                    if p:
                        result.auto_linked.append(
                            {
                                "rider_id": rec.rider_id,
                                "person_id": linked["person_id"],
                                "name": linked["name"],
                                "linked_from": "phone",
                                "retired_placeholders": linked["retired"],
                            }
                        )
                        result.warnings.append(
                            f"Rider {rec.rider_id} matched {linked['name']} by phone"
                            + (
                                f" — placeholder {', '.join(linked['retired'])} retired"
                                if linked["retired"]
                                else ""
                            )
                        )
            if p:
                present_persons[rec.rider_id] = p
                _sync_hub(conn, rec, company, p, result)
                _sync_phone(conn, rec, company, p, result)
            else:
                result.unknown_ids.append(rec.rider_id)
                # The auto-link above refuses whenever it is not certain — two
                # people on one handset, a name that reads like somebody else,
                # a person who already has an id here. Refusing is right, but
                # leaving the operator with a bare id and a payout is how 17
                # "new" riders got created for 16 people we already had. So
                # say who it might be and let them decide.
                # Phone first, because a payout file may carry no name at
                # all; then anyone whose name matches, for the files that do.
                maybe = people_with_phone(conn, rec.mob_no)
                seen_ids = {m["person_id"] for m in maybe}
                maybe += [
                    m
                    for m in find_duplicate_people(conn, rec.name, phones=[rec.mob_no])
                    if m["person_id"] not in seen_ids
                ]
                maybe = maybe[:3]
                result.unknown_riders.append(
                    {
                        "rider_id": rec.rider_id,
                        "name": rec.name or "",
                        "hub": rec.hub or "",
                        "payout": rec.payout,
                        "possible_matches": [
                            {
                                "person_id": m["person_id"],
                                "display_name": m["display_name"],
                                "rider_ids": m["rider_ids"],
                                "evidence": m["evidence"],
                            }
                            for m in maybe
                        ],
                    }
                )
                result.warnings.append(f"Unknown rider_id '{rec.rider_id}' - skipped")
        unreadable = [rec for rec in parsed.records if rec.payout_invalid is not None]
        for rec in unreadable:
            p = present_persons.get(rec.rider_id)
            result.unreadable_riders.append(
                {
                    "rider_id": rec.rider_id,
                    "name": (p["name"] if p else rec.name) or "",
                    "cell": rec.payout_invalid,
                }
            )
        if unreadable and commit:
            ids = ", ".join(r.rider_id for r in unreadable[:10])
            raise UnreadablePayouts(
                f"{company}: {len(unreadable)} rider(s) have a payout cell that is not a "
                f"number ({ids}{' …' if len(unreadable) > 10 else ''}). "
                "Fix the file and upload again."
            )
        present_rider_ids = set(present_persons)
        present_person_ids = {p["person_id"] for p in present_persons.values()}

        held_set = set(holds.held_rider_ids)
        for rid, ov in overrides.per_rider.items():
            if ov.force_hold:
                held_set.add(rid)
            if ov.force_release:
                held_set.discard(rid)
        held_person_ids = set()
        for rid in held_set:
            p = present_persons.get(rid) or _lookup(conn, rid, company)
            if p:
                held_person_ids.add(p["person_id"])

        # Cascade pre-pass
        anchors = conn.execute(
            "SELECT pr.person_id, pr.deduction_rider_id FROM person_registry pr "
            "JOIN ev_assignments ea ON ea.person_id=pr.person_id AND ea.returned_date IS NULL "
            "WHERE pr.deduction_company=?",
            (company,),
        ).fetchall()
        for a in anchors:
            ded = a["deduction_rider_id"]
            if ded in present_rider_ids:
                continue
            for cand_rid, cand_p in present_persons.items():
                if cand_p["person_id"] == a["person_id"]:
                    conn.execute(
                        "UPDATE person_registry SET deduction_rider_id=? WHERE person_id=?",
                        (cand_rid, a["person_id"]),
                    )
                    _txn(
                        conn,
                        person_id=a["person_id"],
                        rider_id=cand_rid,
                        company=company,
                        cycle_start=cycle_start,
                        cycle_end=cycle_end,
                        event_type="DEDUCTION_SWITCH",
                        amount=0.0,
                        balance_after=_balance(conn, a["person_id"]),
                        remarks=f"{ded} -> {cand_rid} (same company)",
                        created_by=created_by,
                    )
                    result.warnings.append(f"Deduction anchor switched: {ded} -> {cand_rid}")
                    cand_p["deduction_rider_id"] = cand_rid
                    break

        # Main pass
        rent_done = set()
        for rec in parsed.records:
            person = present_persons.get(rec.rider_id)
            if not person:
                continue
            if rec.payout_invalid is not None:
                # Present (so no RENT_MISSED), but nothing can be settled from
                # an unreadable amount. Dry run only — commit raised above.
                continue
            pid = person["person_id"]
            ov = overrides.per_rider.get(rec.rider_id, RiderOverride())

            # Rent is charged on the first qualifying cycle that processes
            # this person — regardless of which company that happens to be.
            # Double-charging is prevented by ev_assignments.rent_charged_through:
            # resolve_rent returns rent=0 once it's been advanced past the
            # current cycle_end, so any later company processing the same
            # cycle sees nothing left to charge. The deduction-company anchor
            # remains useful for arrears/dues attribution and as the fallback
            # logger in the absence pass below, but it no longer gates the
            # main rent charge. (Older behavior: gated on deduction_company,
            # which meant a late upload from the deduction company let rent
            # silently slip.)
            charge_here = not ad_hoc and pid not in rent_done
            if charge_here:
                rinfo = resolve_rent(
                    conn,
                    pid,
                    cycle_start,
                    cycle_end,
                    waive_days=ov.waive_days,
                    waive_all=ov.waive_all,
                    rent_override=ov.rent_override,
                )
                rent, rent_days = rinfo.rent, rinfo.days
                ev_id, model = rinfo.ev_id, rinfo.model
                _warn_gap(result, rinfo, rec.rider_id, company, cycle_start)
                for leg in rinfo.legs:
                    if leg.assumed_handover:
                        result.warnings.append(
                            f"{rec.rider_id}@{company}: EV {leg.ev_id} has no handover date — "
                            f"billed from the day the assignment was created "
                            f"({leg.handover_date}). Set the real date and re-run if it differs."
                        )
                # Soft cap: a catch-up window longer than 21 days almost
                # always means a previous cycle was skipped or someone joined
                # late and missed updates. Flag for manual review but bill it.
                if rent_days > 21:
                    result.warnings.append(
                        f"Catch-up window for person_id={pid} "
                        f"({rec.rider_id}@{company}) is {rent_days} days "
                        f"(~{to_rupees(rent):,.0f}). Likely a missed prior cycle or "
                        f"late-onboarded rider — review before commit."
                    )
            else:
                rinfo = None
                rent, rent_days = 0.0, 0
                ev_id, model = _ev_for(conn, pid)

            # Referral bonuses due to this rider (₹250 for each of the referred
            # rider's first four weeks with ₹4,000+ earned) are credited now so
            # they ride out with this cycle's release.
            bonuses = pay_installments(
                conn,
                referrer_person_id=pid,
                company=company,
                cycle_start=cycle_start,
                cycle_end=cycle_end,
                created_by=created_by,
            )
            referral_bonus = sum(b["amount"] for b in bonuses)
            referral_note = "; ".join(
                f"Referral ₹{b['amount'] / 100:,.0f} ({b['installment']}/4) for {b['new_name']}"
                + (
                    f", ₹{b['earned'] / 100:,.0f} in week of {b['week_start']}"
                    if b.get("week_start")
                    else ""
                )
                for b in bonuses
            )
            if bonuses:
                result.referral_bonuses.extend(
                    {**b, "person_id": pid, "rider_id": rec.rider_id, "name": person["name"]}
                    for b in bonuses
                )
            prev_bal = _balance(conn, pid)
            arr_out = _arrears_out(conn, pid)
            # DORMANT DEBT: the person returned their EV (no open assignment,
            # no rent this cycle) but still owes money — EV back-rent, OR
            # general dues their shortfalls rolled into. The debt sits
            # silently off the active view; when a payout shows up anyway,
            # HOLD the whole thing — recover nothing automatically from the
            # EV bucket — so the operator decides (recover, release, or
            # both). Pure bike riders (never held an EV) are exempt: their
            # dues clear normally. force_release overrides.
            dormant_hold = (
                rent == 0
                and not ov.force_release
                and _vehicle_for(conn, pid, company) != "EV"
                and (arr_out > 0 or (prev_bal < 0 and _ever_returned_ev(conn, pid)))
            )
            if dormant_hold:
                owed = arr_out + max(0, -prev_bal)
                result.warnings.append(
                    f"{rec.rider_id} ({person['name']}): payout arrived for a rider with "
                    f"DORMANT debt ({to_rupees(owed):,.0f} owed — EV returned). "
                    "Payout is HELD; no EV arrears were auto-recovered — resolve manually."
                )
            cod_amt_for_settle = holds.per_rider.get(rec.rider_id, 0.0)
            cod_carry = get_cod_arrears(conn, pid)[2]
            # Cross-company pending rent gets folded into THIS cycle's rent.
            pending_xc_before, pending_xc_origin, pending_xc_cycle_end = _get_pending_xc(conn, pid)
            # NEW-CYCLE COLLAPSE: if we're charging fresh rent for a strictly
            # later cycle than the pending bucket's origin, the prior cycle is
            # done with — whatever didn't get recovered cross-company over the
            # past week collapses into general carryforward dues right now,
            # then we proceed with this cycle's rent untainted.
            if (
                charge_here
                and rent > 0
                and pending_xc_before > 0
                and pending_xc_cycle_end
                and pending_xc_cycle_end < _iso(cycle_start)
            ):
                new_bal_after_collapse = prev_bal - pending_xc_before
                _txn(
                    conn,
                    person_id=pid,
                    rider_id=rec.rider_id,
                    company=company,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    event_type="XC_RENT_TO_CARRY",
                    amount=-pending_xc_before,
                    balance_after=new_bal_after_collapse,
                    remarks=(
                        f"Prior cycle's pending rent ({pending_xc_origin}, "
                        f"end {pending_xc_cycle_end}) collapsed to dues at "
                        f"start of new cycle"
                    ),
                    created_by=created_by,
                )
                _set_balance(conn, pid, new_bal_after_collapse, cycle_end)
                _set_pending_xc(conn, pid, 0.0, None, None)
                prev_bal = new_bal_after_collapse
                pending_xc_before = 0.0
                pending_xc_origin = None
                pending_xc_cycle_end = None
            effective_rent = rent + pending_xc_before
            s = apply_settlement(
                rec.payout,
                effective_rent,
                prev_bal,
                0 if dormant_hold else arr_out,  # dormant: recover nothing
                cod_due=cod_amt_for_settle,
                cod_outstanding=cod_carry,
            )

            _txn(
                conn,
                person_id=pid,
                rider_id=rec.rider_id,
                company=company,
                cycle_start=cycle_start,
                cycle_end=cycle_end,
                event_type="PAYOUT",
                amount=rec.payout,
                balance_after=prev_bal + rec.payout,
                created_by=created_by,
            )
            if rent > 0:
                # Guardrail: with a correctly-advanced meter, RENT never covers
                # more days than the cycle spans. rent_days > span means the
                # meter was behind at cycle start (a stuck-meter catch-up); if
                # arrears are ALSO recovered this run, the catch-up may re-bill
                # the very days being clawed back -> a double-charge. Flag it so
                # the operator reviews before committing.
                _span = (
                    date.fromisoformat(_iso(cycle_end)) - date.fromisoformat(_iso(cycle_start))
                ).days + 1
                if rent_days and rent_days > _span and s.arrears_recovered > 0:
                    result.warnings.append(
                        f"person_id={pid} ({rec.rider_id}@{company}): RENT bills "
                        f"{rent_days} days for a {_span}-day cycle while arrears "
                        f"were recovered this run - possible double-charge from a "
                        f"stuck meter. Review before commit "
                        f"(scripts/find_spencers_double_charge.py)."
                    )
                # RENT records ONLY this cycle's rent (not any folded-in pending
                # from a prior cycle). RENT_COLLECTED records the portion of the
                # rider's payout that went toward THIS cycle's rent. Any
                # additional money that landed against carried pending or
                # missed-rent arrears is logged separately as XC_RENT_RECOVERED
                # or RENT_RECOVERED so the EV Rent Details dashboard can show
                # both as "collected" without double-counting expected.
                rent_collected_this_cycle = min(s.rent_paid, rent)
                # Multi-leg breakdown in the remarks: useful when an EV was
                # swapped mid-cycle so the audit trail shows which EV's days
                # contributed. Empty remarks (default "") when there's only
                # one leg.
                rent_remarks = ""
                legs = getattr(rinfo, "legs", []) or []
                billed_legs = [L for L in legs if (L.days or 0) > 0 or (L.rent or 0) > 0]
                if len(billed_legs) > 1:
                    rent_remarks = " + ".join(
                        f"{L.ev_id} {L.days}d ({to_rupees(L.rent):,.2f})" for L in billed_legs
                    )
                rent_txn_id = conn.execute(
                    "INSERT INTO transactions (person_id, rider_id, company, "
                    "cycle_start, cycle_end, event_type, amount, balance_after, "
                    "days, remarks, created_by) "
                    "VALUES (?,?,?,?,?,'RENT',?,?,?,?,?)",
                    (
                        pid,
                        rec.rider_id,
                        company,
                        _iso(cycle_start),
                        _iso(cycle_end),
                        -rent,
                        prev_bal + rec.payout - rent,
                        rent_days,
                        rent_remarks,
                        created_by,
                    ),
                ).lastrowid
                # Day-level ledger: write 'billed' rows for every day each leg
                # contributed. Lets the weekly Raft reconciliation derive
                # missed-vs-collected for any calendar window.
                _ev_materialize_cycle(
                    conn,
                    person_id=pid,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    legs=billed_legs,
                    billing_event_id=rent_txn_id,
                    billing_status="billed",
                )
                if rent_collected_this_cycle > 0:
                    _txn(
                        conn,
                        person_id=pid,
                        rider_id=rec.rider_id,
                        company=company,
                        cycle_start=cycle_start,
                        cycle_end=cycle_end,
                        event_type="RENT_COLLECTED",
                        amount=rent_collected_this_cycle,
                        balance_after=prev_bal + rec.payout - rent + rent_collected_this_cycle,
                        days=rent_days,
                        created_by=created_by,
                        remarks=(
                            "Rent fully collected from payout"
                            if rent_collected_this_cycle >= rent
                            else f"Partial rent collected; {to_rupees(rent - rent_collected_this_cycle):,.2f} rolls to dues"  # noqa: E501
                        ),
                    )
            if s.arrears_recovered > 0:
                record_recovery(
                    conn,
                    pid,
                    s.arrears_recovered,
                    cycle_start,
                    cycle_end,
                    rider_id=rec.rider_id,
                    company=company,
                    created_by=created_by,
                )
                # Heal the oldest 'missed' day-rows for this person up to the
                # recovered amount, so the weekly Raft report knows which past
                # week's miss has now been clawed back.
                recovery_id = conn.execute(
                    "SELECT id FROM transactions WHERE person_id=? "
                    "AND event_type='RENT_RECOVERED' "
                    "AND cycle_start=? AND cycle_end=? "
                    "ORDER BY id DESC LIMIT 1",
                    (pid, _iso(cycle_start), _iso(cycle_end)),
                ).fetchone()
                if recovery_id:
                    _ev_attribute_recovery(
                        conn,
                        person_id=pid,
                        recovery_event_id=recovery_id["id"],
                        amount=s.arrears_recovered,
                    )
            # COD is intentionally NOT recovered or missed via the payout — it's
            # just a HOLD marker. compute_holds already populated cod_holds for
            # this cycle, and is_hold (computed below) flags the rider in
            # the result so the operator can collect COD outside the payout.
            # Dues cleared this cycle (positive cash-flow toward closing prior debt).
            if s.dues_cleared > 0:
                _txn(
                    conn,
                    person_id=pid,
                    rider_id=rec.rider_id,
                    company=company,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    event_type="DUES_CLEARED",
                    amount=s.dues_cleared,
                    balance_after=prev_bal
                    + rec.payout
                    - rent
                    + s.arrears_recovered
                    + s.dues_cleared,
                    remarks="Prior dues recovered from payout",
                    created_by=created_by,
                )
            # Cash actually released to the rider closes the books for this cycle.
            if s.released > 0:
                _txn(
                    conn,
                    person_id=pid,
                    rider_id=rec.rider_id,
                    company=company,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    event_type="RELEASE",
                    amount=-s.released,
                    balance_after=s.new_balance,
                    remarks="Net payout released to rider",
                    created_by=created_by,
                )
            # ── Cross-company rent re-routing ─────────────────────────────────
            # Behavior:
            #   * First-attempt path — fresh shortfall opens pending_xc.
            #   * Subsequent attempts — recover what we can; KEEP the rest
            #     alive (don't collapse to dues). The new-cycle collapse at the
            #     top of the loop handles the "give up" case when a strictly
            #     later cycle's rent arrives.
            rent_short_this_cycle = max(0.0, effective_rent - s.rent_paid)
            final_balance = s.new_balance
            new_pending_xc = pending_xc_before
            new_pending_origin = pending_xc_origin
            new_pending_cycle_end = pending_xc_cycle_end

            if rent_short_this_cycle > 0 and pending_xc_before == 0:
                # First-attempt path — only if the person is at 2+ companies.
                if _is_multi_company(conn, pid):
                    final_balance += rent_short_this_cycle  # un-debit from general dues
                    new_pending_xc = rent_short_this_cycle
                    new_pending_origin = company
                    new_pending_cycle_end = _iso(cycle_end)
                    _txn(
                        conn,
                        person_id=pid,
                        rider_id=rec.rider_id,
                        company=company,
                        cycle_start=cycle_start,
                        cycle_end=cycle_end,
                        event_type="XC_RENT_PENDING",
                        amount=-rent_short_this_cycle,
                        balance_after=final_balance,
                        remarks=("Partial rent held for recovery at other company"),
                        created_by=created_by,
                    )
            elif pending_xc_before > 0:
                # Subsequent attempt within the same cycle window. Split the
                # apply_settlement's rent_paid between current rent and the
                # pending bucket (current paid first): anything beyond
                # current rent goes against pending.
                pending_paid = max(0.0, s.rent_paid - rent)
                pending_remaining = max(0.0, pending_xc_before - pending_paid)
                recovered_xc = pending_xc_before - pending_remaining
                # apply_settlement treated pending as part of THIS cycle's
                # rent; un-debit whatever's still unrecovered so it stays in
                # the pending bucket rather than current_balance.
                final_balance += pending_remaining
                new_pending_xc = pending_remaining
                new_pending_origin = pending_xc_origin if pending_remaining > 0 else None
                new_pending_cycle_end = pending_xc_cycle_end if pending_remaining > 0 else None
                if recovered_xc > 0:
                    xc_id = conn.execute(
                        "INSERT INTO transactions (person_id, rider_id, company, "
                        "cycle_start, cycle_end, event_type, amount, "
                        "balance_after, remarks, created_by) "
                        "VALUES (?,?,?,?,?,'XC_RENT_RECOVERED',?,?,?,?)",
                        (
                            pid,
                            rec.rider_id,
                            company,
                            _iso(cycle_start),
                            _iso(cycle_end),
                            recovered_xc,
                            final_balance,
                            "Pending cross-company rent recovered",
                            created_by,
                        ),
                    ).lastrowid
                    # Heal day-rows for the missed days this XC recovery
                    # actually pays down.
                    _ev_attribute_recovery(
                        conn,
                        person_id=pid,
                        recovery_event_id=xc_id,
                        amount=recovered_xc,
                    )
                # NOTE: no XC_RENT_TO_CARRY here anymore. The remainder stays
                # alive in pending_xc_rent and gets another shot at the next
                # company's run. Only the new-cycle collapse at the top of the
                # loop (when a strictly later cycle's RENT arrives) finally
                # writes it off to general carryforward dues.

            # DUES_CARRY records what carries into the next cycle. Amount is the
            # *change* in the balance this cycle (negative = more dues added).
            balance_delta = final_balance - prev_bal
            if final_balance < 0 or balance_delta != 0:
                _txn(
                    conn,
                    person_id=pid,
                    rider_id=rec.rider_id,
                    company=company,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    event_type="DUES_CARRY",
                    amount=balance_delta,
                    balance_after=final_balance,
                    remarks=("Dues carried forward" if final_balance < 0 else "Balance settled"),
                    created_by=created_by,
                )

            _set_balance(conn, pid, final_balance, cycle_end)
            _set_pending_xc(conn, pid, new_pending_xc, new_pending_origin, new_pending_cycle_end)
            if not ad_hoc:
                # last_seen drives dormancy. A surge day is not evidence that a
                # rider who has otherwise stopped is still working, and marking
                # them here would hide exactly the person the office is looking
                # for. The 12-day worked rule reads the ledger, so a genuine
                # ad-hoc earner still shows as active there.
                _mark_present(conn, pid, cycle_end)
            if charge_here and rinfo and rinfo.has_ev:
                advance_rent_charged_through(
                    conn,
                    pid,
                    cycle_end,
                    assignment_ids={L.assignment_id for L in rinfo.legs},
                )
                rent_done.add(pid)

            is_hold = dormant_hold or pid in held_person_ids or rec.rider_id in held_set
            cod_amt = holds.per_rider.get(rec.rider_id, 0.0)

            rr = RiderResult(
                person_id=pid,
                rider_id=rec.rider_id,
                name=person["name"],
                # Hub as the company file states it (the roster was just synced
                # to it); roster value only when the file has no hub column.
                hub=rec.hub or person["hub"],
                vehicle=person.get("vehicle"),
                company=company,
                ev_id=ev_id,
                model=model,
                payout=rec.payout,
                rent=rent,
                days=rent_days,
                arrears_recovered=s.arrears_recovered,
                dues_cleared=s.dues_cleared,
                prev_balance=prev_bal,
                released=s.released,
                new_balance=s.new_balance,
                new_arrears=arr_out if dormant_hold else s.new_arrears,
                cod_hold=cod_amt,
                is_hold=is_hold,
                remarks=(
                    "HOLD — dormant arrears" if dormant_hold else "HOLD" if is_hold else "PAY"
                ),
                account_no=person["account_no"],
                ifsc=person["ifsc"],
                mob_no=rec.mob_no or person.get("mob_no"),
                orders=getattr(rec, "orders", None),
                referral_bonus=referral_bonus,
                referral_note=referral_note,
            )
            (result.pay_rows if s.released > 0 else result.dues_rows).append(rr)

        # Absence pass — only people who actually have an active rider_master
        # row in THIS company. (deduction_company is just a hint for where rent
        # gets logged; the company scope must come from rider_master directly,
        # otherwise the seed importer's alphabetical default contaminates the
        # INACTIVE sheet with riders from other companies.)
        #
        # Never on an ad-hoc run. An ad-hoc file lists the handful of people
        # paid for a surge; everybody else is missing from it because they were
        # not part of that arrangement, not because they were absent. Running
        # this would charge the whole roster a week of arrears off the back of
        # five surge riders.
        total_missed = 0.0
        for a in (
            []
            if ad_hoc
            else conn.execute(
                "SELECT pr.person_id, pr.display_name, pr.deduction_rider_id "
                "FROM person_registry pr "
                "JOIN ev_assignments ea ON ea.person_id=pr.person_id AND ea.returned_date IS NULL "
                "WHERE EXISTS ("
                "    SELECT 1 FROM rider_master rm "
                "    WHERE rm.person_id = pr.person_id AND rm.company = ? AND rm.is_active = 1"
                # Only ids this company's cycle actually pays. A Zomato
                # Commission (or untyped) id is never in the paid file, and
                # missing from it is not absence — that rider's rent is
                # collected in cash (rent_due), not charged as missed here.
                "    AND COALESCE(rm.payment_model, "
                "        (SELECT _c.payment_model FROM companies _c "
                "         WHERE _c.company_name = rm.company), 'payout_file') "
                "        IN ('payout_file', 'per_order', 'salary')"
                ")",
                (company,),
            ).fetchall()
        ):
            pid = a["person_id"]
            if pid in present_person_ids:
                continue
            rinfo = resolve_rent(conn, pid, cycle_start, cycle_end)
            _warn_gap(result, rinfo, a["deduction_rider_id"] or str(pid), company, cycle_start)
            # NOTE: absence alone no longer collapses a pending_xc_rent bucket.
            # Under the new model, pending stays alive across every company
            # run in the cycle window — it only falls to general carryforward
            # when a strictly later cycle's RENT lands (handled at the top of
            # the present-rider loop above).
            if rinfo.has_ev and rinfo.rent > 0:
                record_missed_rent(
                    conn,
                    pid,
                    rinfo.rent,
                    cycle_start,
                    cycle_end,
                    rider_id=a["deduction_rider_id"] or "",
                    company=company,
                    created_by=created_by,
                    days=rinfo.days,
                )
                # Find the RENT_MISSED transaction we just wrote so we can
                # attribute the missed days back to it in the daily ledger.
                missed_id = conn.execute(
                    "SELECT id FROM transactions WHERE person_id=? "
                    "AND event_type='RENT_MISSED' AND company=? "
                    "AND cycle_start=? AND cycle_end=? "
                    "ORDER BY id DESC LIMIT 1",
                    (pid, company, _iso(cycle_start), _iso(cycle_end)),
                ).fetchone()
                billed_legs = [L for L in (rinfo.legs or []) if (L.days or 0) > 0]
                _ev_materialize_cycle(
                    conn,
                    person_id=pid,
                    cycle_start=cycle_start,
                    cycle_end=cycle_end,
                    legs=billed_legs,
                    billing_event_id=(missed_id["id"] if missed_id else None),
                    billing_status="missed",
                )
                # Advance the meter past the missed window. The missed days
                # now live solely in EV arrears (clawed back later as cash).
                # Leaving the meter behind made the next overlapping cycle
                # re-bill those same days via a catch-up RENT *while* the
                # arrears were also recovered -- double-charging the rider.
                # Advancing here keeps every EV day billed exactly once.
                advance_rent_charged_through(
                    conn,
                    pid,
                    cycle_end,
                    assignment_ids={L.assignment_id for L in rinfo.legs},
                )
                total_missed += rinfo.rent
                # Suspected return: an EV holder absent from payouts two+
                # cycles running usually means the EV went back and nobody
                # told the office. Surface it BEFORE the operator commits.
                prior_misses = conn.execute(
                    "SELECT COUNT(*) FROM transactions WHERE person_id=? "
                    "AND event_type='RENT_MISSED' AND cycle_start < ? "
                    "AND cycle_start > COALESCE((SELECT MAX(cycle_end) FROM transactions "
                    "  WHERE person_id=? AND event_type='PAYOUT'), '0000-00-00')",
                    (pid, _iso(cycle_start), pid),
                ).fetchone()[0]
                if prior_misses >= 1:
                    evs = ", ".join(sorted({L.ev_id for L in rinfo.legs if L.ev_id}))
                    result.warnings.append(
                        f"SUSPECTED RETURN — {a['display_name']} "
                        f"({a['deduction_rider_id'] or pid}@{company}, EV {evs}) has "
                        f"missed rent {prior_misses + 1} cycles in a row. If the EV "
                        f"was returned, record the return with the real date and the "
                        f"wrongly-missed rent reverses automatically."
                    )
            ridx_rows = conn.execute(
                "SELECT rider_id, hub FROM rider_master WHERE person_id=? AND company=?",
                (pid, company),
            ).fetchall()
            ridx = [r["rider_id"] for r in ridx_rows]
            hub = next((r["hub"] for r in ridx_rows if r["hub"]), None)
            cur = _balance(conn, pid)
            arr = _arrears_out(conn, pid)
            veh = _vehicle_for(conn, pid, company)
            reasons = []
            if rinfo.rent > 0:
                reasons.append(f"Missed rent {to_rupees(rinfo.rent):,.0f}")
            if cur < 0:
                reasons.append(f"Dues {to_rupees(-cur):,.0f}")
            if arr > 0:
                reasons.append(f"Arrears {to_rupees(arr):,.0f}")
            result.inactive_rows.append(
                InactiveRider(
                    person_id=pid,
                    name=a["display_name"],
                    rider_ids=ridx,
                    vehicle=veh,
                    hub=hub,
                    ev_id=rinfo.ev_id,
                    model=rinfo.model,
                    current_balance=cur,
                    arrears_outstanding=arr,
                    reason="; ".join(reasons) if reasons else "Absent",
                )
            )

        for adj in overrides.adjustments:
            pid = adj.get("person_id")
            if not pid and adj.get("rider_id"):
                p = _lookup(conn, adj["rider_id"], company)
                if p:
                    pid = p["person_id"]
            if pid and adj.get("amount") and adj.get("reason"):
                post_adjustment(
                    conn,
                    pid,
                    adj["amount"],
                    adj["reason"],
                    created_by,
                    rider_id=adj.get("rider_id", ""),
                    company=company,
                )

        if result.hub_updates:
            shown = ", ".join(
                f"{u['rider_id']}@{u.get('company', company)} "
                f"{u['old_hub'] or '—'} → {u['new_hub']}"
                for u in result.hub_updates[:5]
            )
            more = len(result.hub_updates) - 5
            result.warnings.append(
                f"{len(result.hub_updates)} rider hub(s) updated from the file: {shown}"
                + (f" … +{more} more" if more > 0 else "")
            )
        if result.phone_updates:
            n = len(result.phone_updates)
            filled = sum(1 for u in result.phone_updates if not u["old"])
            result.warnings.append(
                f"{n} rider phone(s) updated from the file"
                + (f" ({filled} were blank)" if filled else "")
            )
        result.file_rider_ids = [rec.rider_id for rec in parsed.records]
        in_file = set(result.file_rider_ids)
        result.hold_rows = []
        for rid, amt in sorted(holds.per_rider.items(), key=lambda x: -x[1]):
            info = holds.rider_info.get(rid) or {}
            p = present_persons.get(rid) or _lookup(conn, rid, company)
            result.hold_rows.append(
                {
                    "rider_id": rid,
                    "amount": amt,
                    "name": (p["name"] if p else None) or info.get("name") or "",
                    "hub": info.get("hub") or (p["hub"] if p else None) or "",
                    "in_payout": rid in in_file,
                }
            )
        all_rows = result.pay_rows + result.dues_rows
        result.totals = {
            "riders_paid": len(result.pay_rows),
            "riders_in_dues": len(result.dues_rows),
            "total_release": round(sum(r.released for r in result.pay_rows), 2),
            "total_rent_charged": round(sum(r.rent for r in all_rows), 2),
            "total_arrears_recovered": round(sum(r.arrears_recovered for r in all_rows), 2),
            "rent_missed_this_cycle": round(total_missed, 2),
            "total_cod_held": round(sum(r.cod_hold for r in all_rows if r.is_hold), 2),
            "held_count": sum(1 for r in all_rows if r.is_hold),
            "inactive_count": len(result.inactive_rows),
        }
        result.committed = commit
        if commit and not ad_hoc:
            # Not on an ad-hoc run — the second half of "no cycle row". The
            # claim at the top of this function is one write; this is the other,
            # and it is the one that actually persists the summary. Missing it
            # would make the surge day read as the week having been paid, and
            # the next normal cycle would find its slot already taken.
            #
            # Cycle tracking: write a company_cycles row so dashboards have a
            # cheap join target instead of recomputing from the transactions
            # table. week_bucket groups the four companies' runs that fall in
            # the same ISO week (Mon-Sun, derived from cycle_end) into a
            # "global cycle" for cross-company dashboards.
            from datetime import date as _date_cls

            ce_d = (
                cycle_end
                if isinstance(cycle_end, _date_cls)
                else _date_cls.fromisoformat(_iso(cycle_end))
            )
            iso_year, iso_week, _ = ce_d.isocalendar()
            week_bucket = f"{iso_year}-W{iso_week:02d}"
            t = result.totals
            total_rent_collected = round(
                sum(
                    min(r.rent, r.rent - (max(0.0, -r.new_balance) if r.is_hold else 0.0))
                    for r in result.pay_rows
                    if getattr(r, "rent", 0) > 0
                ),
                2,
            )
            conn.execute(
                "INSERT INTO company_cycles "
                "(company, cycle_start, cycle_end, week_bucket, "
                " processed_by, rider_count, riders_paid, riders_in_dues, "
                " total_release, total_rent_charged, total_rent_collected, "
                " total_rent_missed) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(company, cycle_start, cycle_end) DO UPDATE SET "
                "  week_bucket=excluded.week_bucket, "
                "  processed_at=datetime('now'), "
                "  processed_by=excluded.processed_by, "
                "  rider_count=excluded.rider_count, "
                "  riders_paid=excluded.riders_paid, "
                "  riders_in_dues=excluded.riders_in_dues, "
                "  total_release=excluded.total_release, "
                "  total_rent_charged=excluded.total_rent_charged, "
                "  total_rent_collected=excluded.total_rent_collected, "
                "  total_rent_missed=excluded.total_rent_missed",
                (
                    company,
                    _iso(cycle_start),
                    _iso(cycle_end),
                    week_bucket,
                    created_by,
                    t["riders_paid"] + t["riders_in_dues"],
                    t["riders_paid"],
                    t["riders_in_dues"],
                    t["total_release"],
                    t["total_rent_charged"],
                    total_rent_collected,
                    t["rent_missed_this_cycle"],
                ),
            )
        # Outside the block above on purpose. conn.commit() used to live inside
        # it, so gating that block on `not ad_hoc` quietly took the commit with
        # it: an ad-hoc run reported success and wrote nothing. Whether the
        # transaction lands is a decision about `commit`, and nothing else.
        if commit:
            # A caller's own bookkeeping for this cycle (Shadowfax records the
            # order days it paid) lands in the same transaction or not at all.
            if before_commit is not None:
                before_commit(conn)
            if save_output is not None:
                save_output(conn, result, run_id)
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return result
