"""Database schema (DDL).

One canonical human is a ``person`` with a stable ``person_id``; a person may
hold many ``rider_id``s across and within companies but rents at most one EV at
a time. EV rent, dues, and EV-rent arrears all follow the person.

See ``DESIGN.md`` for the full rationale behind each table.
"""

from __future__ import annotations

SCHEMA: str = """
-- ── person_registry ─────────────────────────────────────────────────────────
-- Canonical identity. One row = one real human.
--   kyc_no             : Aadhaar (UNIQUE when present); collected later.
--   deduction_company  : which company file triggers this person's EV rent.
--   deduction_rider_id : which rider_id within that company the rent is logged
--                        against. Moves automatically via cascading logic.
CREATE TABLE IF NOT EXISTS person_registry (
    person_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    display_name       TEXT NOT NULL,
    kyc_no             TEXT UNIQUE,
    deduction_company  TEXT,
    deduction_rider_id TEXT,
    aadhaar_no         TEXT,            -- 12 digits, no spaces (numbers only; no scans)
    pan_no             TEXT,            -- AAAAA9999A
    created_at         TEXT DEFAULT (datetime('now'))
);

-- ── rider_master ────────────────────────────────────────────────────────────
-- One row per (rider_id, company). Same person + 2 IDs = 2 rows, one person_id.
-- Each row keeps its own `name`, which preserves aliases after a merge.
CREATE TABLE IF NOT EXISTS rider_master (
    rider_id   TEXT NOT NULL,
    company    TEXT NOT NULL,
    person_id  INTEGER NOT NULL REFERENCES person_registry(person_id),
    name       TEXT,
    hub        TEXT,
    vehicle    TEXT,
    account_no TEXT,
    -- Whose name the account is in. NULL means "the same as the rider" and
    -- every read falls back to `name`, so a stored value always means the
    -- account really is in somebody else's name (a wife, a father). See
    -- migration 0031.
    account_name TEXT,
    ifsc       TEXT,
    mob_no     TEXT,
    email      TEXT,
    is_active  INTEGER NOT NULL DEFAULT 1,
    salary     INTEGER,                        -- paise per cycle (salary companies)
    recruited_by TEXT,                         -- users.email of the recruiter who onboarded them
    payment_model TEXT,                        -- overrides companies.payment_model for this id; NULL = company default
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (rider_id, company)
);
CREATE INDEX IF NOT EXISTS idx_rider_person  ON rider_master (person_id);
CREATE INDEX IF NOT EXISTS idx_rider_company ON rider_master (person_id, company);

-- ── ev_models ───────────────────────────────────────────────────────────────
-- Rate card per provider+model. Daily rate is derived as weekly_rate / 7.
CREATE TABLE IF NOT EXISTS ev_models (
    model_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    provider    TEXT NOT NULL,
    model_name  TEXT NOT NULL,
    weekly_rate INTEGER NOT NULL,
    -- What every one of this model's IDs starts with (Blive: KOL, Raft Blue:
    -- CBICEVD). Optional: NULL means we do not know the pattern and only the
    -- confusable-character check applies. Set it and a mistyped prefix is
    -- refused at the point of entry rather than found in a bill six weeks on.
    id_prefix   TEXT,
    -- 0 retires the model: it stops being offered when somebody adds a
    -- vehicle, in the console and in the recruiter app alike. Units already
    -- on a retired model keep working and keep their rate — retiring is about
    -- what can be created next, never about what exists. See migration 0037.
    is_active   INTEGER NOT NULL DEFAULT 1,
    -- What the PROVIDER charges us per week, when that differs from what the
    -- rider pays (``weekly_rate``). NULL means the two are the same, which is
    -- what every model assumed before Raft's W38 bill showed otherwise. Always
    -- read as COALESCE(provider_rate, weekly_rate). See migration 0038.
    provider_rate INTEGER,
    UNIQUE (provider, model_name)
);

-- ── ev_units ────────────────────────────────────────────────────────────────
-- One row per physical EV. Rate follows the unit's model.
CREATE TABLE IF NOT EXISTS ev_units (
    ev_id    TEXT PRIMARY KEY,
    model_id INTEGER NOT NULL REFERENCES ev_models(model_id),
    status   TEXT NOT NULL DEFAULT 'in_use',   -- in_use | returned | spare
    notes    TEXT
);

-- ── ev_assignments ──────────────────────────────────────────────────────────
-- History of who held which EV and when. The open row (returned_date IS NULL)
-- is the current assignment and is the basis for rent proration.
CREATE TABLE IF NOT EXISTS ev_assignments (
    assignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id     INTEGER NOT NULL REFERENCES person_registry(person_id),
    ev_id         TEXT NOT NULL REFERENCES ev_units(ev_id),
    -- Required. It was nullable, and NULL meant "rent the full cycle", which
    -- was true only while the sole NULL rows came from the go-live import.
    -- Once the app and the importer could also write NULL, an assignment with
    -- no date billed EVERY cycle in full at its own rate — including cycles
    -- that closed before the vehicle left the office. Migration 0029 backfills
    -- the existing NULLs from created_at and makes the column NOT NULL.
    handover_date TEXT NOT NULL,
    returned_date TEXT,           -- NULL => currently held
    rent_charged_through TEXT,    -- last date EV rent billed through
    closeout_pending INTEGER NOT NULL DEFAULT 0, -- 1 = closed, deposit not yet settled (ev_closeouts)
    assigned_by   TEXT,           -- users.email of whoever handed it over
    returned_by   TEXT,           -- users.email of whoever took it back
    created_at    TEXT DEFAULT (datetime('now'))
);
-- What happened to the security deposit when an EV assignment closed. One
-- row per closed assignment once an admin has completed the close-out; the
-- assignment carries closeout_pending=1 until then. Money in paise.
CREATE TABLE IF NOT EXISTS ev_closeouts (
    assignment_id   INTEGER PRIMARY KEY REFERENCES ev_assignments(assignment_id),
    ev_id           TEXT NOT NULL,
    person_id       INTEGER NOT NULL REFERENCES person_registry(person_id),
    sd_returned     INTEGER NOT NULL DEFAULT 0,   -- 1 = deposit handed back to the rider in cash
    sd_amount       INTEGER NOT NULL DEFAULT 0,   -- deposit held (₹2,700 normally)
    damage_charges  INTEGER NOT NULL DEFAULT 0,
    rent_charges    INTEGER NOT NULL DEFAULT 0,   -- rent the admin says is owed
    rent_applied    INTEGER NOT NULL DEFAULT 0,   -- rent actually cleared from the deposit
    refund_due      INTEGER NOT NULL DEFAULT 0,   -- deposit left over for the rider (>= 0)
    refund_mode     TEXT,                         -- next_payout | cash | NULL
    shortfall       INTEGER NOT NULL DEFAULT 0,   -- charges beyond the deposit, added to dues
    note            TEXT,
    created_by      TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

-- ── ev_closeout_reports ─────────────────────────────────────────────────────
-- What the recruiter saw when the EV came back: did the security deposit go
-- back to the rider in cash, and if not, what damage did the vehicle have.
--
-- An observation, not a settlement. No money moves from this table — the
-- admin's close-out (ev_closeouts, above) is still the only place the deposit
-- is applied to arrears and dues — but it is written by the person who was
-- actually there, and the admin's form opens pre-filled from it.
CREATE TABLE IF NOT EXISTS ev_closeout_reports (
    assignment_id  INTEGER PRIMARY KEY REFERENCES ev_assignments(assignment_id),
    ev_id          TEXT NOT NULL,
    person_id      INTEGER NOT NULL REFERENCES person_registry(person_id),
    sd_returned    INTEGER NOT NULL DEFAULT 0,   -- 1 = handed back in cash on the spot
    damage_charges INTEGER NOT NULL DEFAULT 0,   -- paise, as the recruiter assessed it
    damage_note    TEXT,
    photo_key      TEXT,                         -- the damage, in the document store
    reported_by    TEXT NOT NULL,
    reported_at    TEXT DEFAULT (datetime('now'))
);

-- At most one open assignment per person.
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_assignment
    ON ev_assignments (person_id) WHERE returned_date IS NULL;
CREATE INDEX IF NOT EXISTS idx_assignment_person ON ev_assignments (person_id);
CREATE INDEX IF NOT EXISTS idx_assignment_ev     ON ev_assignments (ev_id);

-- ── ev_arrears ──────────────────────────────────────────────────────────────
-- The arrears tab tracks two independent buckets per person, both kept
-- separate from general dues:
--   * EV-rent arrears  (total_missed / total_recovered / outstanding) — from
--     RENT_MISSED / RENT_RECOVERED transactions.
--   * COD-pending arrears (cod_missed / cod_recovered / cod_outstanding) —
--     from COD_MISSED / COD_RECOVERED transactions. COD that can't be cleared
--     from a payout rolls forward and is clawed back exactly like EV rent.
CREATE TABLE IF NOT EXISTS ev_arrears (
    person_id        INTEGER PRIMARY KEY REFERENCES person_registry(person_id),
    total_missed     INTEGER NOT NULL DEFAULT 0,
    total_recovered  INTEGER NOT NULL DEFAULT 0,
    outstanding      INTEGER NOT NULL DEFAULT 0,
    cod_missed       INTEGER NOT NULL DEFAULT 0,
    cod_recovered    INTEGER NOT NULL DEFAULT 0,
    cod_outstanding  INTEGER NOT NULL DEFAULT 0,
    last_updated     TEXT
);

-- ── transactions ────────────────────────────────────────────────────────────
-- Immutable, append-only audit trail. Never UPDATE/DELETE; corrections are new
-- offsetting rows. amount: positive = credit, negative = debit.
--   event_type: PAYOUT | RENT | RENT_MISSED | RENT_DUE | RENT_RECOVERED | RENT_REVERSAL |
--               RENT_WAIVED (last billed day set by hand; amount 0, days = days
--               settled without money — see routes/persons.set_rent_meter) |
--               DEPOSIT_APPLIED (security deposit vs debt on EV closure) |
--               DUES_CARRY | ADJUSTMENT | DEDUCTION_SWITCH | EV_SWAP | OPENING
--   (RENT_REVERSAL: arrears written off because a backdated EV return proved
--   the rent should never have been charged — see domain/return_heal.py)
CREATE TABLE IF NOT EXISTS transactions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id     INTEGER NOT NULL REFERENCES person_registry(person_id),
    rider_id      TEXT,
    company       TEXT,
    cycle_start   TEXT NOT NULL,
    cycle_end     TEXT NOT NULL,
    event_type    TEXT NOT NULL,
    amount        INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    days          INTEGER,
    remarks       TEXT,
    created_at    TEXT DEFAULT (datetime('now')),
    created_by    TEXT
);
CREATE INDEX IF NOT EXISTS idx_txn_person_cycle
    ON transactions (person_id, cycle_start, cycle_end);
CREATE INDEX IF NOT EXISTS idx_txn_rent_guard
    ON transactions (person_id, event_type, cycle_start, cycle_end);

-- Reporting corrections never rewrite the append-only financial ledger.
CREATE TABLE IF NOT EXISTS cycle_reporting_adjustments (
    company TEXT NOT NULL,
    original_start TEXT NOT NULL,
    original_end TEXT NOT NULL,
    corrected_start TEXT,
    corrected_end TEXT,
    excluded INTEGER NOT NULL DEFAULT 0,
    through_transaction_id INTEGER NOT NULL,
    recorded_through TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (company, original_start, original_end)
);
CREATE VIEW IF NOT EXISTS reporting_transactions AS
SELECT t.id, t.person_id, t.rider_id, t.company,
       COALESCE(a.corrected_start, t.cycle_start) AS cycle_start,
       COALESCE(a.corrected_end, t.cycle_end) AS cycle_end,
       t.event_type, t.amount, t.balance_after, t.days, t.remarks, t.created_at, t.created_by
FROM transactions t LEFT JOIN cycle_reporting_adjustments a
ON a.company=t.company AND a.original_start=t.cycle_start AND a.original_end=t.cycle_end
AND t.id<=a.through_transaction_id
WHERE COALESCE(a.excluded,0)=0;

-- ── balances ────────────────────────────────────────────────────────────────
-- General rolling balance per person (negative = dues). EV arrears tracked
-- separately in ev_arrears. ``pending_xc_rent`` is a separate slot used for
-- multi-company riders: when one company's payout can't cover the cycle's EV
-- rent, the shortfall sits here (not in current_balance) so the rider's NEXT
-- payout at any other company gets first crack at recovering it. If that
-- attempt also fails, the engine converts the pending amount to ordinary
-- carryforward (i.e., it's drawn from current_balance going forward).
CREATE TABLE IF NOT EXISTS balances (
    person_id            INTEGER PRIMARY KEY REFERENCES person_registry(person_id),
    current_balance      INTEGER NOT NULL DEFAULT 0,
    pending_xc_rent      INTEGER NOT NULL DEFAULT 0,
    xc_origin_company    TEXT,
    -- cycle_end of the cycle that produced this pending_xc_rent shortfall.
    -- Lets the engine detect "a new cycle's RENT just landed" and collapse
    -- the old pending_xc into general dues before charging fresh rent.
    xc_origin_cycle_end  TEXT,
    last_updated         TEXT
);

-- ── cod_holds ───────────────────────────────────────────────────────────────
-- Persisted COD/hold detail per cycle. Per-rider hold total =
-- SUM(amount) for that rider in that cycle. source: jiffy_sheet | myntra_column
CREATE TABLE IF NOT EXISTS cod_holds (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_start  TEXT NOT NULL,
    cycle_end    TEXT NOT NULL,
    company      TEXT NOT NULL,
    rider_id     TEXT,
    person_id    INTEGER REFERENCES person_registry(person_id),
    worker_code  TEXT,
    order_number TEXT,
    amount       INTEGER NOT NULL DEFAULT 0,
    payment_mode TEXT,
    txn_status   TEXT,
    source       TEXT NOT NULL,
    -- Hub/store code and worker name exactly as the company's COD sheet
    -- states them. A COD rider need not be in the payout (or on the roster),
    -- so the file is the only source for these.
    hub          TEXT,           -- hub NAME (code resolved via hub_codes when known)
    hub_code     TEXT,           -- the code exactly as the COD sheet stated it
    worker_name  TEXT,
    cleared_at   TEXT,           -- NULL until the operator marks the COD collected
    cleared_by   TEXT,
    created_at   TEXT DEFAULT (datetime('now')),
    -- Collected so far (paise). COD can be paid in parts: still owed on a row
    -- is amount - paid, and the row is cleared when paid reaches amount.
    paid         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_cod_cycle
    ON cod_holds (company, cycle_start, cycle_end, rider_id);

-- ── cod_payments ────────────────────────────────────────────────────────────
-- Every COD collection, whole or part, as the operator recorded it. The
-- amount is spread over the person's open cod_holds rows oldest first.
CREATE TABLE IF NOT EXISTS cod_payments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL REFERENCES person_registry(person_id),
    amount      INTEGER NOT NULL,          -- paise
    paid_on     TEXT NOT NULL,
    note        TEXT,
    created_by  TEXT,
    created_at  TEXT DEFAULT (datetime('now'))
);

-- ── hub_codes ───────────────────────────────────────────────────────────────
-- Store/hub code → name, learnt from every payout file that carries both
-- (Spencer's store_ids + store_names). COD sheets state only the code; this
-- is how the HOLD sheet shows "South City" instead of "H012". Codes are
-- stored lower-cased; the latest file wins.
CREATE TABLE IF NOT EXISTS hub_codes (
    company    TEXT NOT NULL,
    code       TEXT NOT NULL,
    name       TEXT NOT NULL,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (company, code)
);

-- ── company_hubs ───────────────────────────────────────────────────────────
-- Stores (hubs) per company. Hubs are free text on rider rows — they arrive
-- with company files and with onboarding — and this table is where an admin
-- says which zone (North / South / Misc) each one is in and, for companies
-- we pay ourselves (per order / salary), what that store pays when it
-- differs from the company default. A rider's zone is their hub's zone, or
-- the zone of the recruiter who onboarded them when the hub has none. Money
-- in paise. Rows are created for every (company, hub) seen on the roster.
CREATE TABLE IF NOT EXISTS company_hubs (
    company             TEXT NOT NULL,
    hub                 TEXT NOT NULL,
    zone                TEXT,                    -- North | South | Misc | NULL (unassigned)
    per_order_rate      INTEGER,                 -- per-order companies: overrides companies.per_order_rate
    salary              INTEGER,                 -- salary companies: default salary for riders here
    incentive_per_order INTEGER,                 -- salary companies: overrides the company figure
    incentive_per_day   INTEGER,
    notes               TEXT,
    is_active           INTEGER NOT NULL DEFAULT 1,
    updated_at          TEXT DEFAULT (datetime('now')),
    updated_by          TEXT,
    PRIMARY KEY (company, hub)
);

-- Where a recruiter was when they opened the app (recruiter app, "Option 1"
-- tracking): one row per open, at most one per 30 minutes per account, no
-- background collection. lat/lng plus a reverse-geocoded area name and the
-- phone's stated accuracy. Admins read it on the web; recruiters see their own.
CREATE TABLE IF NOT EXISTS recruiter_locations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL,
    at         TEXT DEFAULT (datetime('now')),
    lat        REAL NOT NULL,
    lng        REAL NOT NULL,
    accuracy_m REAL,
    area       TEXT,                            -- "Salt Lake, Kolkata" from the phone's geocoder
    source     TEXT DEFAULT 'app_open'
);
CREATE INDEX IF NOT EXISTS idx_recruiter_locations_email ON recruiter_locations (email, at DESC);

-- Referrals: an existing rider brought a new one. Once the new rider has
-- worked 4 weeks (28 days from onboarding, still active, at least one payout
-- received) the referrer earns ₹1,000 in two ₹500 instalments — the first in
-- the payout processed after the month is reached, the second in the next.
-- Paid as ADJUSTMENT credits inside the payout engine; money in paise.
CREATE TABLE IF NOT EXISTS referrals (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    new_person_id        INTEGER NOT NULL UNIQUE REFERENCES person_registry(person_id),
    referrer_person_id   INTEGER NOT NULL REFERENCES person_registry(person_id),
    company              TEXT,                        -- company of the new rider id
    created_by           TEXT,
    created_at           TEXT DEFAULT (datetime('now')),
    qualified_on         TEXT,                        -- date the 4 weeks were reached
    installments_paid    INTEGER NOT NULL DEFAULT 0,  -- 0..2
    last_paid_cycle_end  TEXT,
    status               TEXT NOT NULL DEFAULT 'open', -- open | paying | paid | closed | void
    note                 TEXT,
    -- Weeks (1-4) already paid under the ₹250-a-week rule, e.g. "1,2,4".
    -- NULL = a referral that started paying under the old 2 × ₹500 rule.
    weeks_paid           TEXT
);
CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals (referrer_person_id, status);

-- EV requests: a recruiter asking the fleet desk for N vehicles for a store.
-- A queue for the office (open → fulfilled / rejected / cancelled); the
-- actual allotment still happens on the EV pages. No money here.
CREATE TABLE IF NOT EXISTS ev_requests (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT DEFAULT (datetime('now')),
    created_by         TEXT NOT NULL,               -- recruiter email
    quantity           INTEGER NOT NULL,            -- units asked for
    hub                TEXT,                        -- store they are asking for
    company            TEXT,
    zone               TEXT,                        -- store's zone, else the recruiter's
    note               TEXT,
    status             TEXT NOT NULL DEFAULT 'open', -- open | fulfilled | rejected | cancelled
    fulfilled_quantity INTEGER,                     -- units actually given
    resolved_by        TEXT,
    resolved_at        TEXT,
    resolution_note    TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_requests_status ON ev_requests (status, created_at DESC);

-- What the recruiter app says when it dies. There is no logcat on a phone in
-- a store, so the app posts its start-up breadcrumb trail (and the stack
-- trace, when there was one) to POST /app/crash. Unauthenticated: the crash
-- usually happens before anyone can sign in.
CREATE TABLE IF NOT EXISTS app_crashes (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT DEFAULT (datetime('now')),
    version TEXT,                                -- app versionName
    device  TEXT,                                -- manufacturer + model
    android TEXT,                                -- release + API level
    kind    TEXT NOT NULL DEFAULT 'crash',       -- crash | trail (died with no exception)
    email   TEXT,                                -- signed-in user, when the app knew
    trail   TEXT,                                -- start-up breadcrumbs
    detail  TEXT                                 -- stack trace
);

-- ── companies ───────────────────────────────────────────────────────────────
-- Parser configuration. Onboarding a company = a row here (+ a parser).
--   payout_sheet : '0' (index) or 'pattern:<substr>' to match a sheet by name.
--   hold_style   : 'sheet' (separate COD line-item sheet, e.g. Jiffy)
--                | 'column' (inline COD-Pending column, e.g. Myntra) | NULL
CREATE TABLE IF NOT EXISTS companies (
    company_name       TEXT PRIMARY KEY,
    parser_type        TEXT NOT NULL,
    payout_sheet       TEXT,
    rider_id_column    TEXT NOT NULL,
    payout_column      TEXT NOT NULL,
    -- Optional column name in the company file holding the orders/deliveries
    -- count (Spencer's: Delivered Order, Myntra: Total Order Completed, etc.).
    -- Read straight through to the PAY/DUES sheets so payouts show orders.
    orders_column      TEXT,
    has_hold_sheet     INTEGER NOT NULL DEFAULT 0,
    hold_style         TEXT,
    hold_sheet         TEXT,
    hold_key_column    TEXT,
    hold_amount_column TEXT,
    hold_status_column TEXT,
    is_active          INTEGER NOT NULL DEFAULT 1,
    -- Name of another company whose rider IDs this company reuses (Nykaa pays
    -- Blitz riders under their Blitz IDs). An unknown rider_id in this
    -- company's file that exists under that company is linked automatically.
    rider_ids_shared_with TEXT,
    -- How the company pays (2026-09):
    --   payout_file : they send a payout file; we parse it, deduct rent, release
    --   per_order   : no file — the office counts orders and pays per_order_rate
    --   direct      : they pay riders themselves; we only keep the roster
    payment_model      TEXT NOT NULL DEFAULT 'payout_file',
    -- weekly | monthly | slots (Spencer's 1-7 / 8-14 / 15-21 / 22-end)
    cadence            TEXT NOT NULL DEFAULT 'weekly',
    per_order_rate     INTEGER,            -- paise per order (per_order only)
    notes              TEXT,
    -- salary model: each rider_master row carries its salary per cycle; the
    -- company sets the expected working days per cycle (a day short is
    -- salary / expected_days off) and the incentives added on top.
    salary_expected_days INTEGER NOT NULL DEFAULT 26,
    incentive_per_order  INTEGER NOT NULL DEFAULT 0,  -- paise per order delivered
    incentive_per_day    INTEGER NOT NULL DEFAULT 0,  -- paise per day present
    rate_model         TEXT                -- per_order only: NULL = flat per_order_rate; 'pincode_ratecard' = company_pincode_rates
);

-- ── per-order pay by pincode (Shadowfax) ────────────────────────────────────
-- What we pay a rider per order of each type, by delivery pincode. Rows with
-- a later effective_from supersede earlier ones from that date on, so a new
-- card never rewrites what an old cycle was paid at. Money in paise.
CREATE TABLE IF NOT EXISTS company_pincode_rates (
    company        TEXT NOT NULL REFERENCES companies(company_name),
    pincode        TEXT NOT NULL,
    cluster        TEXT,
    rvp            INTEGER NOT NULL,
    cod            INTEGER NOT NULL,
    ppd            INTEGER NOT NULL,
    sdd            INTEGER NOT NULL,
    club           INTEGER NOT NULL,
    effective_from TEXT NOT NULL,
    updated_at     TEXT DEFAULT (datetime('now')),
    updated_by     TEXT,
    PRIMARY KEY (company, pincode, effective_from)
);

-- ── order days already paid (multi-file per-order cycles) ───────────────────
-- A client that sends cumulative daily snapshots repeats every earlier day of
-- the month in each file. A committed cycle records the (rider, order_date)
-- pairs it paid, with what it paid, so a later upload leaves them out and a
-- revision after payment is reported rather than paid twice.
CREATE TABLE IF NOT EXISTS payout_order_days (
    company     TEXT NOT NULL,
    rider_id    TEXT NOT NULL,
    order_date  TEXT NOT NULL,
    orders      INTEGER NOT NULL DEFAULT 0,
    gross       INTEGER NOT NULL DEFAULT 0,           -- paise paid for the day
    cycle_start TEXT NOT NULL,
    cycle_end   TEXT NOT NULL,
    created_at  TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (company, rider_id, order_date)
);

-- ── salary_inputs ───────────────────────────────────────────────────────────
-- What the office marked for a salaried rider in a cycle (days present,
-- orders) and the pay it produced. Written on commit; the ledger carries the
-- PAYOUT, this keeps the working.
CREATE TABLE IF NOT EXISTS salary_inputs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company      TEXT NOT NULL,
    cycle_start  TEXT NOT NULL,
    cycle_end    TEXT NOT NULL,
    rider_id     TEXT NOT NULL,
    person_id    INTEGER,
    days_present REAL NOT NULL DEFAULT 0,
    orders       REAL NOT NULL DEFAULT 0,
    salary       INTEGER NOT NULL DEFAULT 0,   -- paise per cycle at the time
    base_pay     INTEGER NOT NULL DEFAULT 0,   -- salary less days off
    incentives   INTEGER NOT NULL DEFAULT 0,
    payout       INTEGER NOT NULL DEFAULT 0,   -- base_pay + incentives
    created_at   TEXT DEFAULT (datetime('now')),
    created_by   TEXT
);
CREATE INDEX IF NOT EXISTS idx_salary_inputs_cycle
    ON salary_inputs (company, cycle_start, cycle_end);

-- ── users ───────────────────────────────────────────────────────────────────
-- Login credentials. bcrypt-hashed passwords only.
CREATE TABLE IF NOT EXISTS users (
    email         TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user',   -- creator | admin | recruiter | user
    is_active     INTEGER NOT NULL DEFAULT 1,
    phone         TEXT,                           -- E.164 (+91…); second login id
    zone          TEXT,                           -- North | South: the recruiter's patch (app to-do list)
    -- Head recruiter: a flag, not a rank. They stay a `recruiter` for every
    -- permission check in the codebase; what this adds is sight of what other
    -- recruiters have done. See migration 0032.
    is_head       INTEGER NOT NULL DEFAULT 0,
    -- How far that sight reaches. 'zone' (the default) is the zone on this
    -- row; 'field' is every recruiter in every zone, and then the zone above
    -- stops mattering for supervision.
    --
    -- A column rather than reading it off a NULL zone, which is how the office
    -- first described it: a head with no zone was refused because it would be
    -- silent, and clearing a zone would hand somebody the whole company by
    -- accident. See migration 0035 and auth.heads_field.
    head_scope    TEXT NOT NULL DEFAULT 'zone',
    display_name  TEXT,                           -- what the console shows instead of the email
    created_at    TEXT DEFAULT (datetime('now')),
    -- The web console's bell: the newest activity_log id this user has seen.
    seen_activity_id INTEGER NOT NULL DEFAULT 0,
    -- The app's Notices badge: when this user last opened Notices.
    seen_notices_at TEXT
);

-- ── vacancies ("gaps") ──────────────────────────────────────────────────────
-- Riders a company / store needs, posted from the console and shown to the
-- recruiters of that zone in the app (api/routes/notices.py). zone NULL = all
-- zones. The fill count is not stored: it is the riders onboarded there since
-- created_at, counted live.
CREATE TABLE IF NOT EXISTS vacancies (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    company        TEXT NOT NULL,
    hub            TEXT,
    zone           TEXT,
    riders_needed  INTEGER NOT NULL,
    joining_bonus  INTEGER,                    -- paise, optional
    note           TEXT,
    closes_on      TEXT,
    status         TEXT NOT NULL DEFAULT 'open', -- open | closed
    created_by     TEXT,
    created_at     TEXT DEFAULT (datetime('now')),
    updated_at     TEXT,
    closed_at      TEXT
);

-- ── rate_cards ──────────────────────────────────────────────────────────────
-- What a company (or one store of it) pays a rider, as shown to recruiters.
-- Versioned: the row with the latest effective_from on or before today is in
-- force. lines is JSON [{label, amount (paise), unit, note}]; the optional
-- file is the company's own card (picture / PDF) in the document store.
CREATE TABLE IF NOT EXISTS rate_cards (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    company        TEXT NOT NULL,
    hub            TEXT,
    effective_from TEXT NOT NULL,
    lines          TEXT NOT NULL DEFAULT '[]',
    notes          TEXT,
    file_key       TEXT,
    file_type      TEXT,
    file_name      TEXT,
    created_by     TEXT,
    created_at     TEXT DEFAULT (datetime('now'))
);

-- ── recruiter_profiles ──────────────────────────────────────────────────────
-- A recruiter's own details, kept off `users` so a row of login credentials
-- never sits beside bank and identity numbers. One row per recruiter, written
-- by the recruiter from the app's Profile tab.
--
-- account_no / aadhaar_no / pan_no are masked on every response except the
-- recruiter reading their own profile and an admin opening that recruiter's
-- profile page; no list or table ever carries them in full. photo_key points
-- into the same document store rider photos use.
CREATE TABLE IF NOT EXISTS recruiter_profiles (
    email        TEXT PRIMARY KEY REFERENCES users(email),
    full_name    TEXT,
    phone        TEXT,
    address      TEXT,
    account_name TEXT,
    account_no   TEXT,
    ifsc         TEXT,
    bank_name    TEXT,
    aadhaar_no   TEXT,                            -- 12 digits, no spaces
    pan_no       TEXT,                            -- AAAAA9999A
    photo_key    TEXT,
    updated_at   TEXT DEFAULT (datetime('now'))
);

-- ── adhoc_runs ──────────────────────────────────────────────────────────────
-- A payment that is not a cycle. Companies hitting a surge hire riders from
-- outside for a day or three and pay them separately; the office receives a
-- file for money already agreed and puts it through the books. Deliberately
-- NOT company_cycles: an ad-hoc run must never make a week read as paid.
-- file_digest is who was paid and how much, so the same payment cannot go out
-- twice — the unique index refuses it inside the engine's own transaction.
CREATE TABLE IF NOT EXISTS adhoc_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company     TEXT NOT NULL,
    ran_on      TEXT NOT NULL,
    label       TEXT,
    file_digest TEXT NOT NULL,
    riders      INTEGER NOT NULL DEFAULT 0,
    total_paid  INTEGER NOT NULL DEFAULT 0,   -- paise
    created_by  TEXT,
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_adhoc_digest
    ON adhoc_runs (company, file_digest);

-- ── recruiter_shifts ────────────────────────────────────────────────────────
-- The vehicle odometer at the start and end of a recruiter's day, typed in by
-- the recruiter with a photo of the dash each time. distance = end_km -
-- start_km; the month's sum is what the fuel compensation is paid on, so the
-- photos are the evidence behind the claim. Whole kilometres — that is what a
-- dash reads. One row per (email, day): re-saving corrects rather than repeats.
CREATE TABLE IF NOT EXISTS recruiter_shifts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL,
    day             TEXT NOT NULL,                 -- YYYY-MM-DD
    start_km        INTEGER,
    start_photo_key TEXT,
    start_at        TEXT,
    end_km          INTEGER,
    end_photo_key   TEXT,
    end_at          TEXT,
    note            TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_recruiter_shift_day
    ON recruiter_shifts (email, day);
-- idx_users_phone (unique, partial) is created by migration 0010, which runs
-- AFTER this script: on a database that predates the column, creating the
-- index here would fail before the migration could add the column
-- (the 2026-09-05 crash-loop on the live server).

-- ── refresh_tokens ──────────────────────────────────────────────────────────
-- Long-lived sessions for the recruiter app (payout/auth/sessions.py). Only
-- the SHA-256 of the token is kept; rotation links old → new via replaced_by.
CREATE TABLE IF NOT EXISTS refresh_tokens (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash    TEXT NOT NULL UNIQUE,
    email         TEXT NOT NULL,
    client        TEXT,                         -- "android <model>" as the app reports it
    created_at    TEXT DEFAULT (datetime('now')),
    last_used_at  TEXT,
    expires_at    TEXT NOT NULL,
    revoked_at    TEXT,
    revoke_reason TEXT,
    replaced_by   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_refresh_tokens_email ON refresh_tokens (email);

-- ── company_cycles ──────────────────────────────────────────────────────────
-- One row per committed engine run (per company per cycle). Records the
-- headline numbers so dashboards can render cross-company stats without
-- recomputing from transactions every time. ``week_bucket`` is the ISO
-- week derived from cycle_end (YYYY-Www) — group by this column to roll up
-- multiple companies' runs into a "global cycle" for the same calendar week.
CREATE TABLE IF NOT EXISTS company_cycles (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    company              TEXT NOT NULL,
    cycle_start          TEXT NOT NULL,
    cycle_end            TEXT NOT NULL,
    week_bucket          TEXT NOT NULL,
    processed_at         TEXT DEFAULT (datetime('now')),
    processed_by         TEXT,
    rider_count          INTEGER NOT NULL DEFAULT 0,
    riders_paid          INTEGER NOT NULL DEFAULT 0,
    riders_in_dues       INTEGER NOT NULL DEFAULT 0,
    total_release        INTEGER NOT NULL DEFAULT 0,
    total_rent_charged   INTEGER NOT NULL DEFAULT 0,
    total_rent_collected INTEGER NOT NULL DEFAULT 0,
    total_rent_missed    INTEGER NOT NULL DEFAULT 0,
    UNIQUE(company, cycle_start, cycle_end)
);
CREATE INDEX IF NOT EXISTS idx_company_cycles_bucket
    ON company_cycles (week_bucket DESC);

-- The exact XLSX sent on commit, kept separately from dashboard run metadata.
CREATE TABLE IF NOT EXISTS payout_workbooks (
    cycle_id    INTEGER UNIQUE REFERENCES company_cycles(id) ON DELETE CASCADE,
    adhoc_id    INTEGER UNIQUE REFERENCES adhoc_runs(id) ON DELETE CASCADE,
    cycle_start TEXT NOT NULL,
    filename    TEXT NOT NULL,
    content     BLOB NOT NULL,
    CHECK ((cycle_id IS NULL) <> (adhoc_id IS NULL))
);

-- ── ev_daily_ledger ─────────────────────────────────────────────────────────
-- Day-level source of truth for "what we owe the EV provider" and "what we
-- collected". One row per (ev_id, day) for every day an EV has existed
-- (in_use, idle, or in maintenance). Populated by the engine on every cycle
-- commit (per-leg expansion) and by EV state changes (assign, return,
-- maintenance close). Provider-agnostic — works for Raft, Blive, or any
-- future provider. See payout/domain/ev_daily.py for the helpers.
CREATE TABLE IF NOT EXISTS ev_daily_ledger (
    ev_id                  TEXT NOT NULL REFERENCES ev_units(ev_id),
    day                    TEXT NOT NULL,                       -- ISO date
    state                  TEXT NOT NULL,                       -- billable | handover_free | return_free | maintenance | unassigned
    assigned_person_id     INTEGER REFERENCES person_registry(person_id),
    daily_cost             INTEGER NOT NULL DEFAULT 0,             -- = weekly_rate / 7 when the day is billable to a rider
    provider_cost          INTEGER NOT NULL DEFAULT 0,             -- always weekly_rate/7 — what we owe the EV provider regardless
    billing_status         TEXT,                                -- billed | missed | recovered | pending | waived
    cycle_event_id         INTEGER,                             -- the RENT / RENT_MISSED row that produced this billing_status
    recovery_event_id      INTEGER,                             -- the RENT_RECOVERED / XC_RENT_RECOVERED row that healed a 'missed' day
    last_updated           TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (ev_id, day)
);
CREATE INDEX IF NOT EXISTS idx_evdaily_day        ON ev_daily_ledger (day);
CREATE INDEX IF NOT EXISTS idx_evdaily_status     ON ev_daily_ledger (billing_status);
CREATE INDEX IF NOT EXISTS idx_evdaily_person_day ON ev_daily_ledger (assigned_person_id, day);


-- ── provider_bills ──────────────────────────────────────────────────────────
-- One row per uploaded provider bill (Raft weekly, Blive monthly, etc.). The
-- parsed lines live in ``provider_bill_lines``. The tally view joins each
-- line against our ``ev_daily_ledger`` for the bill's period to surface
-- discrepancies between the provider's charge and what we computed.
CREATE TABLE IF NOT EXISTS provider_bills (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    provider        TEXT NOT NULL,                     -- 'Raft' | 'Blive' | …
    period_start    TEXT NOT NULL,                     -- ISO date inclusive
    period_end      TEXT NOT NULL,                     -- ISO date inclusive
    bill_total      INTEGER NOT NULL DEFAULT 0,           -- sum from the file
    line_count      INTEGER NOT NULL DEFAULT 0,
    file_name       TEXT,
    uploaded_at     TEXT DEFAULT (datetime('now')),
    uploaded_by     TEXT,
    notes           TEXT
);
CREATE INDEX IF NOT EXISTS idx_provider_bills_provider
    ON provider_bills (provider, period_end DESC);

CREATE TABLE IF NOT EXISTS provider_bill_lines (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id         INTEGER NOT NULL REFERENCES provider_bills(id),
    line_no         INTEGER,
    ev_id_raw       TEXT,                              -- as it appeared in the file
    ev_id           TEXT,                              -- normalised; NULL if unmatched
    their_amount    INTEGER NOT NULL DEFAULT 0,
    status_note     TEXT,                              -- last column: maintenance / closed / etc.
    -- Filled when we tally against ev_daily_ledger:
    our_amount      INTEGER,
    discrepancy     INTEGER,                              -- their_amount − our_amount
    notes           TEXT,
    -- The three things the provider knows about the rider that the tally does
    -- not need but the weekly reconciliation cannot work without. The name is
    -- the important one: it is how a unit we renamed is recognised (they keep
    -- billing the old id), how a disagreement about who holds a vehicle
    -- surfaces at all, and how one person record covering two different men
    -- gets caught. See migration 0034 and domain/provider_bill.py.
    provider_name   TEXT,                              -- their spelling of the rider
    vin             TEXT,
    deploy_date     TEXT
);
CREATE INDEX IF NOT EXISTS idx_bill_lines_bill ON provider_bill_lines (bill_id);
CREATE INDEX IF NOT EXISTS idx_bill_lines_ev   ON provider_bill_lines (ev_id);

-- ── audit_log ───────────────────────────────────────────────────────────────
-- Every state-changing HTTP request (POST / PATCH / DELETE / PUT) made by an
-- authenticated user is written here. Read by admins and the creator — it was
-- creator-only until 2026-09, on the theory that peer pressure would distort
-- the log, but an admin who cannot see what happened cannot do their job.
-- Two things follow from that widening: the acting role is masked through
-- visible_role on the way out, so the creator tier stays invisible below
-- itself, and body_excerpt is scrubbed of credentials AND of identity and bank
-- numbers before it is stored (api/middleware.py) — the routes that write
-- those keep them out of the activity feed, and a verbatim copy of the request
-- sitting here would undo that one layer up.
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT DEFAULT (datetime('now')),
    email       TEXT,                 -- NULL for anonymous (e.g. login)
    role        TEXT,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    status_code INTEGER,
    duration_ms INTEGER,
    body_excerpt TEXT,                -- first ~500 chars of the request body
    ip          TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_email ON audit_log (email);
CREATE INDEX IF NOT EXISTS idx_audit_at    ON audit_log (at DESC);

-- ── activity_log ────────────────────────────────────────────────────────────
-- What people DID, in business terms (audit_log above is the raw HTTP trail).
-- One row per operator action on a rider, person, EV, document or request:
-- who, when, which action, which entity, and a JSON blob of what changed.
-- Admins and the creator review recruiters' work here; recruiters see only
-- their own rows.
CREATE TABLE IF NOT EXISTS activity_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT DEFAULT (datetime('now')),
    email        TEXT NOT NULL,
    role         TEXT,
    action       TEXT NOT NULL,      -- rider.create | ev.assign | document.upload | ...
    entity_type  TEXT NOT NULL,      -- rider | person | ev | document | request
    entity_id    TEXT NOT NULL,      -- rider_id@company, person_id, ev_id, doc id ...
    entity_label TEXT,               -- human label (rider name, EV id) for the feed
    person_id    INTEGER,            -- the person concerned, when there is one
    details      TEXT,               -- JSON: fields changed, before/after, notes
    -- Where the caller was (recruiter app, X-Client-Location header). Only
    -- stamped on actions; the app never tracks in the background.
    lat          REAL,
    lng          REAL,
    accuracy_m   REAL
);
CREATE INDEX IF NOT EXISTS idx_activity_email  ON activity_log (email, at DESC);
CREATE INDEX IF NOT EXISTS idx_activity_at     ON activity_log (at DESC);
CREATE INDEX IF NOT EXISTS idx_activity_person ON activity_log (person_id);

-- ── rider_documents ─────────────────────────────────────────────────────────
-- KYC / onboarding files per person. The bytes live in the document store
-- (local disk or an S3-compatible bucket — payout.documents); this row is
-- the index. Deleting the row deletes the object.
CREATE TABLE IF NOT EXISTS rider_documents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id    INTEGER NOT NULL REFERENCES person_registry(person_id),
    doc_type     TEXT NOT NULL,      -- aadhaar | pan | driving_licence | bank_proof | photo | agreement | other
    filename     TEXT NOT NULL,      -- as uploaded
    content_type TEXT NOT NULL,
    size_bytes   INTEGER NOT NULL,
    storage_key  TEXT NOT NULL UNIQUE,
    notes        TEXT,
    uploaded_by  TEXT NOT NULL,
    uploaded_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_docs_person ON rider_documents (person_id);

-- ── money_requests ──────────────────────────────────────────────────────────
-- A recruiter cannot touch money. They can ask: "credit/debit this person
-- ₹X because …". The request sits OPEN and highlighted until an admin
-- approves it (which posts the ledger adjustment) or rejects it.
CREATE TABLE IF NOT EXISTS money_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at      TEXT DEFAULT (datetime('now')),
    created_by      TEXT NOT NULL,
    person_id       INTEGER NOT NULL REFERENCES person_registry(person_id),
    direction       TEXT NOT NULL,   -- credit | debit
    amount          INTEGER NOT NULL, -- paise, always positive
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open', -- open | approved | rejected
    resolved_by     TEXT,
    resolved_at     TEXT,
    resolution_note TEXT,
    applied_amount  INTEGER          -- paise actually posted (admin may adjust)
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON money_requests (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_requests_person ON money_requests (person_id);

-- ── password_reset_tokens ───────────────────────────────────────────────────
-- 6-digit OTPs the user enters to reset a forgotten password. Tokens are
-- single-use and expire 10 minutes after issue.
CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL,
    otp_hash   TEXT NOT NULL,             -- bcrypt of the 6 digits
    expires_at TEXT NOT NULL,
    used_at    TEXT,                      -- NULL until the OTP is consumed
    attempts   INTEGER NOT NULL DEFAULT 0, -- wrong guesses; locked after MAX_OTP_ATTEMPTS
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pwd_reset_email ON password_reset_tokens (email);

-- ── status_tracking ─────────────────────────────────────────────────────────
-- Per-person activity. INACTIVE output highlights people with dues or an EV
-- not yet returned.
CREATE TABLE IF NOT EXISTS status_tracking (
    person_id   INTEGER PRIMARY KEY REFERENCES person_registry(person_id),
    status      TEXT NOT NULL DEFAULT 'active',   -- active | inactive
    last_seen   TEXT,
    ev_returned INTEGER NOT NULL DEFAULT 0
);

-- ── payment_uploads ─────────────────────────────────────────────────────────
-- One row per uploaded bank MIS report. Each upload is parsed into multiple
-- payment_lines, each of which is matched against the rider roster and then
-- resolved (success → no action; failed → either marked paid via UPI or the
-- amount is credited back to the rider's ledger).
CREATE TABLE IF NOT EXISTS payment_uploads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name    TEXT NOT NULL,
    uploaded_at  TEXT DEFAULT (datetime('now')),
    uploaded_by  TEXT,
    line_count   INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    unmatched_count INTEGER NOT NULL DEFAULT 0,
    notes        TEXT
);

-- ── payment_lines ───────────────────────────────────────────────────────────
-- One row per beneficiary line in a MIS report.
--   bank_status        : 'Success' | 'Failed' | 'Rejected' | other (as parsed)
--   match_status       : 'matched' (joined to a person via account+ifsc) |
--                        'name_matched' (joined via fuzzy name) |
--                        'unmatched' (no roster hit)
--   resolution_method  : NULL until operator acts. Then one of:
--                          'bank_ok'        — successful bank transfer, nothing to do
--                          'upi_paid'       — operator paid the rider via UPI QR
--                          'credit_ledger'  — failed and money added back to balance
CREATE TABLE IF NOT EXISTS payment_lines (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id        INTEGER NOT NULL REFERENCES payment_uploads(id) ON DELETE CASCADE,
    line_no          INTEGER,
    pymt_mode        TEXT,
    bene_name        TEXT,
    bene_account_no  TEXT,
    bene_ifsc        TEXT,
    amount           INTEGER NOT NULL DEFAULT 0,
    remark           TEXT,
    pymt_date        TEXT,
    bank_status      TEXT,
    utr              TEXT,
    customer_ref     TEXT,
    person_id        INTEGER REFERENCES person_registry(person_id),
    matched_name     TEXT,
    match_status     TEXT NOT NULL DEFAULT 'unmatched',
    resolution_method TEXT,
    resolved_at      TEXT,
    resolved_by      TEXT,
    transaction_id   INTEGER REFERENCES transactions(id)
);
CREATE INDEX IF NOT EXISTS idx_pl_upload ON payment_lines (upload_id);
CREATE INDEX IF NOT EXISTS idx_pl_person ON payment_lines (person_id);

-- ── ev_maintenance ──────────────────────────────────────────────────────────
-- EV downtime windows. The rent engine excludes any chargeable day that falls
-- inside a window for that EV (auto-applied every cycle).
-- "Suspected EV return" dismissals: the operator confirmed the rider still
-- holds the unit (genuinely absent, sponsored EV whose rent is written off,
-- ...). kind='sponsored' hides the assignment for good; other kinds resurface
-- it once the missed streak grows by 4 more cycles past missed_cycles_then.
CREATE TABLE IF NOT EXISTS suspected_return_dismissals (
    assignment_id      INTEGER PRIMARY KEY REFERENCES ev_assignments(assignment_id),
    kind               TEXT NOT NULL,          -- absent | sponsored | other
    reason             TEXT NOT NULL,
    missed_cycles_then INTEGER NOT NULL DEFAULT 0,
    dismissed_by       TEXT,
    dismissed_at       TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ev_maintenance (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ev_id      TEXT NOT NULL REFERENCES ev_units(ev_id),
    from_date  TEXT NOT NULL,
    to_date    TEXT,                  -- NULL = still in maintenance, no return date yet
    reason     TEXT,
    -- What was wrong, photographed on the way out; and what came back, on the
    -- way in. Both optional: a recruiter on a dying phone must still be able
    -- to log a fault. Keys point into the same document store rider photos do.
    out_photo_key TEXT,
    in_photo_key  TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    created_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_maint_ev ON ev_maintenance (ev_id);

-- Corrections the office makes to a reconciled provider-bill line.
--
-- Keyed on ev_id, NOT the bill line, and that is the deliberate part. Most of
-- what gets corrected is not in the database at all: which vehicles actually
-- came back, which rider is really on a unit, that two person records are one
-- man. Keyed by the line, a correction would die with its week and have to be
-- made again every Monday. Keyed by the vehicle it carries forward, and a unit
-- marked returned in one week is flagged the moment the provider bills it in
-- the next.
CREATE TABLE IF NOT EXISTS provider_bill_overrides (
    ev_id    TEXT NOT NULL,
    field    TEXT NOT NULL,
    value    TEXT,
    note     TEXT,
    set_by   TEXT,
    set_at   TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (ev_id, field)
);
"""  # noqa: E501


def apply_schema(conn) -> None:
    """Create all tables and indexes if they do not already exist.

    On Postgres the SQLite DDL is translated first (identity columns, BIGINT,
    datetime defaults); on SQLite it runs verbatim.
    """
    from payout.config import DB_URL

    if DB_URL:
        from payout.db.connection import translate_ddl

        conn.executescript(translate_ddl(SCHEMA))
    else:
        conn.executescript(SCHEMA)
