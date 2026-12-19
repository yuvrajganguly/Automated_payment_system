"""Pydantic schemas for API requests and responses."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


# ── Auth ────────────────────────────────────────────────────────────────────
class ExportSelection(BaseModel):
    """Optional filtered scope for an export: only these row ids."""

    ids: list[str | int] | None = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    email: str
    # Seconds until access_token expires; app clients refresh before then.
    expires_in: int | None = None
    # Only when the login named a device (the recruiter app): a long-lived
    # token to trade for new access tokens at POST /auth/refresh. Shown once.
    refresh_token: str | None = None


class RefreshIn(BaseModel):
    refresh_token: str


class LogoutIn(BaseModel):
    refresh_token: str | None = None


class UserOut(BaseModel):
    email: str
    role: str
    phone: str | None = None
    # What to call them on screen. The email is a login credential; only
    # endpoints that have looked the real name up send this.
    name: str | None = None


# ── Companies ───────────────────────────────────────────────────────────────
PAYMENT_MODELS = ("payout_file", "per_order", "direct", "salary")
CADENCES = ("weekly", "monthly", "slots")


class CompanyOut(BaseModel):
    company_name: str
    parser_type: str
    payout_column: str
    has_hold_sheet: bool
    hold_style: str | None = None
    is_active: bool
    # Another company whose rider IDs this one reuses (Nykaa -> Blitz).
    rider_ids_shared_with: str | None = None
    # How they pay: payout_file (they send a file we process), per_order (no
    # file; we count orders and pay per_order_rate), direct (they pay riders).
    payment_model: str = "payout_file"
    cadence: str = "weekly"
    per_order_rate: int | None = None  # paise; rupeeized on the way out
    notes: str | None = None
    # salary model
    salary_expected_days: int = 26
    incentive_per_order: int = 0  # paise; rupeeized on the way out
    incentive_per_day: int = 0
    rate_model: str | None = None  # per_order: None = flat rate; 'pincode_ratecard'
    payout_sheet: str | None = None
    rider_id_column: str | None = None
    orders_column: str | None = None
    hold_sheet: str | None = None
    hold_key_column: str | None = None
    hold_amount_column: str | None = None
    hold_status_column: str | None = None
    active_riders: int = 0
    rider_ids: int = 0
    hubs: int = 0  # stores on file for this company (Admin → Hubs)


class CompanyHubIn(BaseModel):
    """A store given while creating a company: name + optional zone."""

    hub: str
    zone: str | None = None  # North | South | Misc


class CompanyIn(BaseModel):
    """Create a company from the Admin → Companies page. Column names are only
    needed for payout_file companies; per_order needs a rate."""

    company_name: str
    payment_model: str = "direct"  # the safe default: nothing to process until told otherwise
    cadence: str = "weekly"
    per_order_rate: float | None = None  # rupees per order
    notes: str | None = None
    salary_expected_days: int | None = None
    incentive_per_order: float | None = None  # rupees
    incentive_per_day: float | None = None  # rupees
    rate_model: str | None = None  # per_order only: 'pincode_ratecard' or blank
    rider_ids_shared_with: str | None = None
    parser_type: str | None = None
    payout_sheet: str | None = None
    rider_id_column: str | None = None
    payout_column: str | None = None
    orders_column: str | None = None
    hold_style: str | None = None  # 'sheet' | 'column' | None
    hold_sheet: str | None = None
    hold_key_column: str | None = None
    hold_amount_column: str | None = None
    hold_status_column: str | None = None
    # Stores this company operates from, created alongside it.
    hubs: list[CompanyHubIn] = []


class CompanyPatch(BaseModel):
    payment_model: str | None = None
    cadence: str | None = None
    per_order_rate: float | None = None  # rupees per order
    notes: str | None = None
    salary_expected_days: int | None = None
    incentive_per_order: float | None = None  # rupees
    incentive_per_day: float | None = None  # rupees
    rate_model: str | None = None  # per_order only: 'pincode_ratecard' or blank
    rider_ids_shared_with: str | None = None
    is_active: bool | None = None
    parser_type: str | None = None
    payout_sheet: str | None = None
    rider_id_column: str | None = None
    payout_column: str | None = None
    orders_column: str | None = None
    hold_style: str | None = None
    hold_sheet: str | None = None
    hold_key_column: str | None = None
    hold_amount_column: str | None = None
    hold_status_column: str | None = None


# ── Riders + Persons ────────────────────────────────────────────────────────
class RiderIn(BaseModel):
    rider_id: str | None = None  # empty/None → auto-generated placeholder
    company: str
    name: str
    hub: str | None = None
    vehicle: str | None = None
    account_no: str | None = None
    # Whose name the account is in. Leave blank when it is the rider's own —
    # blank is stored as NULL and every read falls back to `name`, so a value
    # here always means the account is in somebody else's name.
    account_name: str | None = None
    ifsc: str | None = None
    mob_no: str | None = None
    # Attach this new rider_master row to an existing person, instead of
    # creating a fresh one by display_name lookup. Used when adding a person
    # to a second company. Bank account, IFSC and phone left blank are then
    # copied from the person's latest rider row (see RiderOut.copied_from).
    person_id: int | None = None
    # A rider with the same NAME at this company already exists and the
    # operator has seen the warning and wants a separate person anyway
    # (two "Amit Naskar"s). A matching bank account is never bypassed.
    allow_duplicate_name: bool = False
    # The cross-company check found somebody who looks like the same man —
    # matching name AND a shared phone, account, Aadhaar or PAN — and the
    # operator says it really is a different person. Separate from
    # ``allow_duplicate_name`` on purpose: that one means "two riders at this
    # company happen to share a name", which is common, and an old client
    # sending it must not thereby wave through a shared phone number, which is
    # not. Defaults false, so a client that has never heard of this check gets
    # its protection.
    confirm_new_person: bool = False
    # Optional identity numbers, stored on the person.
    aadhaar_no: str | None = None
    pan_no: str | None = None
    # An existing rider who brought this one in (referral bonus after 4 weeks).
    referred_by_person_id: int | None = None
    # How this id is paid, where the company runs several kinds (Zomato:
    # per_order = Flat, salary = Salary, commission = Commission). Blank =
    # the company's default.
    payment_model: str | None = None


class IdentityIn(BaseModel):
    """PATCH /persons/{id}/identity — blank clears a field; omit to keep it."""

    aadhaar_no: str | None = None
    pan_no: str | None = None


class RiderOut(BaseModel):
    rider_id: str
    company: str
    person_id: int
    name: str | None = None
    hub: str | None = None
    vehicle: str | None = None
    account_no: str | None = None
    # NULL when the account is in the rider's own name; clients show `name`.
    account_name: str | None = None
    ifsc: str | None = None
    mob_no: str | None = None
    is_active: bool = True
    salary: int | None = None  # paise per cycle (salary companies); rupeeized out
    recruited_by: str | None = None  # users.email of who onboarded this rider id
    recruited_by_name: str | None = None  # their display name (rider page only)
    added_on: str | None = None  # date this rider id was created (rider page only)
    payment_model: str | None = None  # overrides the company's for this id; None = company default
    zone: str | None = None  # North | South from the hub, None when unassigned
    # Has a paysheet company paid this rider for a cycle ending in the last 12
    # days (payout/domain/worked.py)? `is_active` above is the roster flag an
    # operator sets by hand; this one is what the ledger actually shows.
    working: bool | None = None
    last_worked_on: str | None = None  # end date of the last cycle they were paid for
    referred_by: str | None = None  # referrer's name, only on the create response
    # Set on create-for-existing-person when blank fields were filled from
    # another of their rider rows: {"from": "JI10000@Jiffy", "fields": [...]}.
    copied_from: dict | None = None


class RiderPatch(BaseModel):
    """Partial update of a rider_master row. Send only the fields you want
    to change. Any field that's a column of rider_master is editable — including
    rider_id and company. Changes to those will cascade through transactions,
    cod_holds and person_registry.deduction_*."""

    name: str | None = None
    hub: str | None = None
    vehicle: str | None = None
    account_no: str | None = None
    # Send "" to clear it back to "the same as the rider".
    account_name: str | None = None
    ifsc: str | None = None
    mob_no: str | None = None
    is_active: bool | None = None
    salary: float | None = None  # rupees per cycle (salary companies)
    recruited_by: str | None = None  # admin only: hand the rider to another recruiter
    payment_model: str | None = (
        None  # admin only: payout_file | per_order | salary | direct | commission | "" (clear)  # noqa: E501
    )
    new_rider_id: str | None = None
    new_company: str | None = None


class EvSummary(BaseModel):
    ev_id: str
    provider: str
    model: str
    weekly_rate: float
    handover_date: str | None = None
    rent_charged_through: str | None = None
    # in_use normally; maintenance while it is in the workshop. A rider keeps
    # their assignment through a repair, so the two states both appear here.
    status: str | None = None


class EvHistoryItem(BaseModel):
    assignment_id: int
    ev_id: str
    provider: str | None = None
    model: str | None = None
    weekly_rate: float
    handover_date: str | None = None
    returned_date: str | None = None
    rent_charged_through: str | None = None


class PersonOut(BaseModel):
    person_id: int
    display_name: str
    deduction_company: str | None = None
    deduction_rider_id: str | None = None
    aadhaar_no: str | None = None  # 12 digits
    pan_no: str | None = None  # AAAAA9999A
    # None for recruiters — they never see money.
    current_balance: float | None = None
    arrears_outstanding: float | None = None
    riders: list[RiderOut] = Field(default_factory=list)
    ev: EvSummary | None = None
    # Closed + open EV assignments, newest first. Carried on the model so the
    # `-> PersonOut` response filter doesn't strip it (it used to: the handler
    # merged ev_history on top of the model and FastAPI dropped the unknown
    # key, so no rider ever showed EV history).
    ev_history: list[EvHistoryItem] = Field(default_factory=list)


class SplitRiderSpec(BaseModel):
    rider_id: str
    company: str


class SplitPersonIn(BaseModel):
    """Carve one or more rider_master rows out of a person into a brand-new
    person. The new person inherits whatever ledger you opt to transfer; the
    rest stays on the original."""

    rider_ids: list[SplitRiderSpec]
    new_display_name: str | None = None
    transfer_open_ev: bool = False  # move the open ev_assignment to the new person
    transfer_balance_fraction: float = 0.0  # 0 = keep with source, 1 = move all to new
    transfer_arrears_fraction: float = 0.0


class LinkRidersIn(BaseModel):
    # Person-ID based: pick two people from the Riders page and merge.
    # rider_id-based fields are kept optional for backwards compatibility.
    primary_person_id: int | None = None
    secondary_person_id: int | None = None
    primary_rider_id: str | None = None
    primary_company: str | None = None
    secondary_rider_id: str | None = None
    secondary_company: str | None = None


class RenameRiderIdIn(BaseModel):
    """Attach a real rider_id to a placeholder (e.g. QSPEND0001 → 67163_MNOW000312).
    The (current rider_id, company) pair is renamed in place; all references in
    transactions, ev_assignments and rider_master follow."""

    person_id: int
    company: str
    new_rider_id: str
    # Optional: if you know which placeholder you're targeting, name it. Otherwise
    # the route picks the only rider_id this person has at that company (errors
    # if there's more than one).
    current_rider_id: str | None = None


# ── EVs ─────────────────────────────────────────────────────────────────────
class EvModelOut(BaseModel):
    model_id: int
    provider: str
    model_name: str
    weekly_rate: float
    # What this model's EV IDs start with; None when the pattern is unknown.
    id_prefix: str | None = None
    # False means retired: still valid for the units that carry it, no longer
    # offered when adding one.
    is_active: bool = True
    # What the provider invoices us per week. None means the same as
    # weekly_rate, which is what it was for every model until Raft's W38 bill.
    provider_rate: float | None = None


class EvUnitIn(BaseModel):
    ev_id: str
    provider: str
    model: str
    notes: str | None = None
    # Optional: bind this new unit to a person right away.
    person_id: int | None = None
    handover_date: date | None = None


class EvUnitOut(BaseModel):
    ev_id: str
    provider: str
    model: str
    weekly_rate: float
    status: str
    notes: str | None = None
    current_rider_id: str | None = None
    current_person_id: int | None = None
    current_rider_name: str | None = None
    hub: str | None = None
    zone: str | None = None  # from the holder's hub; None when spare / unassigned
    recruited_by: str | None = None  # who onboarded the holder (comma-joined if several)
    holder_active: bool | None = None  # False = the holder has no active rider id left
    total_dues: int | None = None  # holder's EV-rent arrears + general dues (paise; rupeeized out)
    handover_date: str | None = None
    rent_charged_through: str | None = None


class EvCloseoutIn(BaseModel):
    """The admin's answer when an EV assignment has closed. Rupees in."""

    sd_returned: bool = False  # deposit handed back to the rider in cash
    sd_amount: float | None = None  # deposit held; default ₹2,700
    damage_charges: float = 0
    rent_charges: float | None = None  # default: what the books say is owed
    credit_next_payout: bool = True  # leftover deposit → rider's next payout (else cash)
    note: str | None = None


class EvCloseoutReportIn(BaseModel):
    """What the recruiter saw when the EV came back. Rupees in.

    Deliberately smaller than ``EvCloseoutIn``: a field report answers the two
    questions the person holding the vehicle can answer, and says nothing about
    how the deposit is applied — that is the office's decision.
    """

    sd_returned: bool = False  # deposit handed back to the rider on the spot
    damage_charges: float = 0  # only meaningful when the deposit was kept
    damage_note: str | None = Field(None, max_length=400)


class EvAssignIn(BaseModel):
    """Assign an EV to a person — either directly by ``person_id`` or via a
    (rider_id, company) pair. Person ID is the unambiguous handle (a person
    can ride for several companies; names and rider IDs collide)."""

    ev_id: str
    person_id: int | None = None
    rider_id: str | None = None
    company: str | None = None
    handover_date: date | None = None


class BackrentIn(BaseModel):
    ev_id: str
    amount: float | None = None  # rupees; omit to use the computed amount


class EvReturnIn(BaseModel):
    rider_id: str | None = None
    company: str | None = None
    ev_id: str | None = None
    returned_date: date | None = None


class EvAmendReturnIn(BaseModel):
    """Correct the return date of an ALREADY-closed assignment to an earlier
    day (news of a return often arrives after someone clicked Return with
    today's date). The books heal the same way as a backdated return."""

    ev_id: str
    returned_date: date


class MaintenanceIn(BaseModel):
    ev_id: str
    from_date: date
    to_date: date | None = None  # open-ended ('still in maintenance')
    reason: str | None = None


class MaintenanceClose(BaseModel):
    to_date: date | None = None  # default: today


class MaintenanceOut(BaseModel):
    id: int
    ev_id: str
    from_date: str
    to_date: str | None = None
    reason: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    # Whether a picture exists, not the picture. The image is a separate GET
    # so a list of thirty maintenance rows is not thirty megabytes, and so a
    # client can decide whether to draw a thumbnail at all.
    has_out_photo: bool = False
    has_in_photo: bool = False


# ── Ledger ──────────────────────────────────────────────────────────────────
class TransactionOut(BaseModel):
    id: int
    person_id: int
    rider_id: str | None = None
    company: str | None = None
    cycle_start: str
    cycle_end: str
    event_type: str
    amount: float
    balance_after: float
    days: int | None = None
    remarks: str | None = None
    created_at: str | None = None
    created_by: str | None = None


class AdjustmentIn(BaseModel):
    rider_id: str | None = None
    person_id: int | None = None
    company: str | None = None
    amount: float
    reason: str


class RentPaymentIn(BaseModel):
    """Manual rent payment by a rider. The amount is split across outstanding
    EV-arrears first (RENT_RECOVERED), then current-cycle rent (RENT_COLLECTED),
    so it shows up correctly in EV Rent Details."""

    person_id: int | None = None
    rider_id: str | None = None
    company: str | None = None
    amount: float = Field(..., gt=0, description="Positive — amount the rider just paid.")
    paid_on: str | None = Field(None, description="ISO date the rider paid (defaults to today).")
    # Optional rent coverage window. When supplied, RENT_COLLECTED is logged
    # against this window (instead of the rider's last RENT cycle) and the EV's
    # rent_charged_through advances to period_end — so the next automated cycle
    # won't re-charge for the same days.
    period_start: str | None = Field(
        None, description="ISO date — start of the rent window this payment covers."
    )
    period_end: str | None = Field(
        None, description="ISO date — end (inclusive) of the rent window this payment covers."
    )
    remarks: str | None = None
    # Guardrail (01-Jul-2026 incident): the meter may only advance as far as
    # the money reaches. Advancing past that requires this explicit override —
    # e.g. a documented waiver — and should be rare.
    force_advance: bool = Field(
        False,
        description="Allow rent_charged_through to advance beyond what "
        "the paid amount covers. Requires a clear reason in remarks.",
    )


# ── Arrears ─────────────────────────────────────────────────────────────────
class ArrearsOut(BaseModel):
    person_id: int
    display_name: str
    ev_id: str | None = None
    model: str | None = None
    total_missed: float
    total_recovered: float
    outstanding: float
    last_updated: str | None = None


# ── Cycle overrides ─────────────────────────────────────────────────────────
class RiderOverrideIn(BaseModel):
    rider_id: str
    waive_days: int = 0
    waive_all: bool = False
    rent_override: float | None = None
    force_hold: bool = False
    force_release: bool = False


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str
