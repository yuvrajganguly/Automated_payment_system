"""Notices for the field: rider gaps (vacancies) and rate cards.

The office posts them from the web console; recruiters read them in the app's
Notices screen, which carries an unread badge.

**Gaps.** "Kaptan · Salt Lake needs 6 riders." A gap names a company and,
usually, a store; its zone comes from the store (Admin → Hubs) or is chosen
for hub-less companies (Zomato, Blitz), and "All" reaches every zone. A
recruiter sees the gaps of their own zone. The fill count is live: every
rider id created at that company (and store, when the gap names one) since
the gap was posted counts once per person, so "6 needed" becomes "2 more"
without anybody updating it. A gap stops showing in the app when it is closed
or past its closing date; once filled it stays, marked filled, so the field
sees it was met.

**Rate cards.** What a company pays a rider — structured lines (label,
amount, unit, note) plus free notes and, optionally, the company's own card as
a picture or PDF. One per company, or per store where a store pays
differently. Cards are versioned by ``effective_from``: posting a new card
never rewrites what an old one said, and the app shows the card in force
today.

GET  /api/notices/vacancies            admin: every gap with fill counts
POST /api/notices/vacancies            admin: post a gap
PATCH /api/notices/vacancies/{id}      admin: change it, close or reopen it
GET  /api/notices/rate-cards           admin: cards (current; ?history=1 for all)
POST /api/notices/rate-cards           admin: post a card (a new version)
POST /api/notices/rate-cards/{id}/file admin: attach the company's own card
GET  /api/notices/rate-cards/{id}/file anyone signed in: the attachment
GET  /api/notices/feed                 the app: my zone's open gaps, current cards, unread
POST /api/notices/feed/seen            the app: mark them read
"""

from __future__ import annotations

import json
import uuid
from datetime import date

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from payout.api.auth import get_current_user, require_admin
from payout.api.routes.hubs import fenced_zone, normalize_zone
from payout.db import get_connection
from payout.documents import ALLOWED_CONTENT_TYPES, MAX_DOCUMENT_BYTES, get_storage
from payout.domain.activity import record_activity
from payout.money import to_paise

router = APIRouter()


# ── gaps ─────────────────────────────────────────────────────────────────────


class VacancyIn(BaseModel):
    company: str
    hub: str | None = None
    zone: str | None = None  # North | South | Misc | All — only needed without a hub
    riders_needed: int = Field(ge=1, le=1000)
    joining_bonus: float | None = Field(default=None, ge=0)  # rupees, optional
    note: str | None = Field(default=None, max_length=300)
    closes_on: date | None = None


class VacancyPatch(BaseModel):
    riders_needed: int | None = Field(default=None, ge=1, le=1000)
    joining_bonus: float | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=300)
    closes_on: date | None = None
    clear_closes_on: bool = False
    status: str | None = None  # open | closed


_FILLED_SQL = (
    "(SELECT COUNT(DISTINCT rm.person_id) FROM rider_master rm "
    " WHERE LOWER(rm.company) = LOWER(v.company) "
    "   AND (v.hub IS NULL OR LOWER(TRIM(COALESCE(rm.hub, ''))) = LOWER(TRIM(v.hub))) "
    "   AND rm.created_at >= v.created_at)"
)


def _vacancy(r) -> dict:
    d = dict(r)
    filled = int(d.pop("filled") or 0)
    d["filled"] = min(filled, int(d["riders_needed"]))
    d["remaining"] = max(0, int(d["riders_needed"]) - filled)
    today = date.today().isoformat()
    if d["status"] == "closed":
        d["state"] = "closed"
    elif d["remaining"] == 0:
        d["state"] = "filled"
    elif d.get("closes_on") and str(d["closes_on"]) < today:
        d["state"] = "expired"
    else:
        d["state"] = "open"
    d["zone"] = d.get("zone") or "All"
    return d


def _vacancies(conn, *, where: str = "1=1", params: tuple = ()) -> list[dict]:
    rows = conn.execute(
        "SELECT v.id, v.company, v.hub, v.zone, v.riders_needed, v.joining_bonus, v.note, "
        "       v.closes_on, v.status, v.created_by, v.created_at, v.closed_at, "
        f"      {_FILLED_SQL} AS filled "  # noqa: S608 - literal
        f"FROM vacancies v WHERE {where} ORDER BY v.created_at DESC, v.id DESC",  # noqa: S608
        params,
    ).fetchall()
    return [_vacancy(r) for r in rows]


def _zone_for(conn, company: str, hub: str | None, asked: str | None) -> str | None:
    """The store's zone when it has one; else what was asked. None = all zones."""
    if hub:
        row = conn.execute(
            "SELECT zone FROM company_hubs WHERE LOWER(company)=LOWER(?) "
            "AND LOWER(TRIM(hub))=LOWER(TRIM(?))",
            (company, hub),
        ).fetchone()
        if row and row["zone"]:
            return row["zone"]
    choice = (asked or "").strip().lower()
    if choice == "all":
        return None
    if not choice:
        if hub:
            return None  # a store nobody has placed yet: everybody sees it
        raise HTTPException(
            400,
            "Pick a zone (North / South / Misc / All) — this gap names no store to take it from",
        )
    return normalize_zone(asked)


@router.get("/vacancies")
def list_vacancies(
    status: str = Query("all", pattern="^(all|open)$"),
    _: dict = Depends(require_admin),
) -> list[dict]:
    with get_connection() as conn:
        out = _vacancies(conn)
    return [v for v in out if status == "all" or v["state"] == "open"]


@router.post("/vacancies", status_code=201)
def post_vacancy(body: VacancyIn, user: dict = Depends(require_admin)) -> dict:
    company = body.company.strip()
    hub = (body.hub or "").strip() or None
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM companies WHERE company_name=?", (company,)).fetchone():
            raise HTTPException(404, f"Unknown company '{company}'")
        zone = _zone_for(conn, company, hub, body.zone)
        cur = conn.execute(
            "INSERT INTO vacancies (company, hub, zone, riders_needed, joining_bonus, note, "
            "closes_on, status, created_by) VALUES (?,?,?,?,?,?,?, 'open', ?)",
            (
                company,
                hub,
                zone,
                body.riders_needed,
                to_paise(body.joining_bonus) if body.joining_bonus else None,
                (body.note or "").strip() or None,
                body.closes_on.isoformat() if body.closes_on else None,
                user["email"],
            ),
        )
        vid = cur.lastrowid
        record_activity(
            conn,
            user,
            "notice.vacancy",
            entity_type="notice",
            entity_id=vid,
            label=f"{company}{' · ' + hub if hub else ''}: {body.riders_needed} riders",
            details={"zone": zone, "riders_needed": body.riders_needed},
        )
        out = _vacancies(conn, where="v.id=?", params=(vid,))[0]
        conn.commit()
    return out


@router.patch("/vacancies/{vid}")
def patch_vacancy(vid: int, body: VacancyPatch, user: dict = Depends(require_admin)) -> dict:
    fields: dict = {}
    if body.riders_needed is not None:
        fields["riders_needed"] = body.riders_needed
    if body.joining_bonus is not None:
        fields["joining_bonus"] = to_paise(body.joining_bonus) if body.joining_bonus else None
    if body.note is not None:
        fields["note"] = body.note.strip() or None
    if body.closes_on is not None:
        fields["closes_on"] = body.closes_on.isoformat()
    if body.clear_closes_on:
        fields["closes_on"] = None
    if body.status is not None:
        if body.status not in ("open", "closed"):
            raise HTTPException(400, "status must be open or closed")
        fields["status"] = body.status
    if not fields:
        raise HTTPException(400, "Nothing to change")
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM vacancies WHERE id=?", (vid,)).fetchone():
            raise HTTPException(404, "Gap not found")
        sets = ", ".join(f"{k}=?" for k in fields)
        extra = ""
        if fields.get("status") == "closed":
            extra = ", closed_at=datetime('now')"
        elif fields.get("status") == "open":
            extra = ", closed_at=NULL"
        conn.execute(
            f"UPDATE vacancies SET {sets}{extra}, updated_at=datetime('now') WHERE id=?",  # noqa: S608
            (*fields.values(), vid),
        )
        record_activity(
            conn,
            user,
            "notice.vacancy_edit",
            entity_type="notice",
            entity_id=vid,
            details={k: v for k, v in fields.items()},
        )
        out = _vacancies(conn, where="v.id=?", params=(vid,))[0]
        conn.commit()
    return out


# ── rate cards ───────────────────────────────────────────────────────────────


class RateLine(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    amount: float | None = Field(default=None, ge=0)  # rupees
    unit: str | None = Field(default=None, max_length=40)  # "per order", "per day", "per week"
    note: str | None = Field(default=None, max_length=160)


class RateCardIn(BaseModel):
    company: str
    hub: str | None = None
    effective_from: date | None = None  # default today
    lines: list[RateLine] = Field(default_factory=list, max_length=30)
    notes: str | None = Field(default=None, max_length=1000)


def _card(r) -> dict:
    d = dict(r)
    try:
        d["lines"] = json.loads(d.get("lines") or "[]")
    except ValueError:
        d["lines"] = []
    d["has_file"] = bool(d.pop("file_key", None))
    return d


_CARD_COLS = (
    "id, company, hub, effective_from, lines, notes, file_key, file_type, file_name, "
    "created_by, created_at"
)


def _current_cards(conn, today: str) -> list[dict]:
    """The card in force today for each (company, store)."""
    rows = conn.execute(
        f"SELECT {_CARD_COLS} FROM rate_cards WHERE effective_from <= ? "  # noqa: S608
        "ORDER BY company, COALESCE(hub, ''), effective_from DESC, id DESC",
        (today,),
    ).fetchall()
    seen: set[tuple] = set()
    out = []
    for r in rows:
        key = (r["company"].lower(), (r["hub"] or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(_card(r))
    return out


@router.get("/rate-cards")
def list_rate_cards(
    history: bool = Query(False),
    _: dict = Depends(require_admin),
) -> list[dict]:
    with get_connection() as conn:
        if history:
            rows = conn.execute(
                f"SELECT {_CARD_COLS} FROM rate_cards "  # noqa: S608
                "ORDER BY company, COALESCE(hub, ''), effective_from DESC, id DESC"
            ).fetchall()
            return [_card(r) for r in rows]
        return _current_cards(conn, date.today().isoformat())


@router.post("/rate-cards", status_code=201)
def post_rate_card(body: RateCardIn, user: dict = Depends(require_admin)) -> dict:
    company = body.company.strip()
    hub = (body.hub or "").strip() or None
    if not body.lines and not (body.notes or "").strip():
        raise HTTPException(400, "A rate card needs at least one line or a note")
    lines = [
        {
            "label": ln.label.strip(),
            "amount": to_paise(ln.amount) if ln.amount is not None else None,
            "unit": (ln.unit or "").strip() or None,
            "note": (ln.note or "").strip() or None,
        }
        for ln in body.lines
    ]
    eff = (body.effective_from or date.today()).isoformat()
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM companies WHERE company_name=?", (company,)).fetchone():
            raise HTTPException(404, f"Unknown company '{company}'")
        cur = conn.execute(
            "INSERT INTO rate_cards (company, hub, effective_from, lines, notes, created_by) "
            "VALUES (?,?,?,?,?,?)",
            (
                company,
                hub,
                eff,
                json.dumps(lines),
                (body.notes or "").strip() or None,
                user["email"],
            ),
        )
        cid = cur.lastrowid
        record_activity(
            conn,
            user,
            "notice.rate_card",
            entity_type="notice",
            entity_id=cid,
            label=f"{company}{' · ' + hub if hub else ''} from {eff}",
            details={"lines": len(lines)},
        )
        row = conn.execute(
            f"SELECT {_CARD_COLS} FROM rate_cards WHERE id=?",
            (cid,),  # noqa: S608
        ).fetchone()
        conn.commit()
    return _card(row)


@router.post("/rate-cards/{cid}/file")
async def attach_rate_card_file(
    cid: int, file: UploadFile = File(...), user: dict = Depends(require_admin)
) -> dict:
    ctype = (file.content_type or "").split(";")[0].strip().lower()
    if ctype not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, f"Only {', '.join(ALLOWED_CONTENT_TYPES)} are accepted")
    data = await file.read()
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise HTTPException(413, "File too large")
    key = f"rate_cards/{int(cid)}/{uuid.uuid4().hex}.{ALLOWED_CONTENT_TYPES[ctype]}"
    with get_connection() as conn:
        if not conn.execute("SELECT 1 FROM rate_cards WHERE id=?", (cid,)).fetchone():
            raise HTTPException(404, "Rate card not found")
        get_storage().put(key, data, ctype)
        conn.execute(
            "UPDATE rate_cards SET file_key=?, file_type=?, file_name=? WHERE id=?",
            (key, ctype, (file.filename or "rate-card").strip()[:200], cid),
        )
        record_activity(conn, user, "notice.rate_card_file", entity_type="notice", entity_id=cid)
        row = conn.execute(
            f"SELECT {_CARD_COLS} FROM rate_cards WHERE id=?",
            (cid,),  # noqa: S608
        ).fetchone()
        conn.commit()
    return _card(row)


@router.get("/rate-cards/{cid}/file")
def rate_card_file(cid: int, _: dict = Depends(get_current_user)) -> Response:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT file_key, file_type, file_name FROM rate_cards WHERE id=?", (cid,)
        ).fetchone()
    if not row or not row["file_key"]:
        raise HTTPException(404, "No file on this rate card")
    try:
        data = get_storage().get(row["file_key"])
    except FileNotFoundError as exc:
        raise HTTPException(410, "The file is missing from the store") from exc
    safe = (row["file_name"] or "rate-card").replace('"', "")
    return Response(
        content=data,
        media_type=row["file_type"],
        headers={"Content-Disposition": f'inline; filename="{safe}"'},
    )


# ── the app's Notices screen ─────────────────────────────────────────────────


def _feed(conn, user: dict) -> dict:
    fence = fenced_zone(user)
    gaps = [
        v
        for v in _vacancies(conn, where="v.status='open'")
        if v["state"] in ("open", "filled")
        and (fence is None or v["zone"] == "All" or v["zone"].lower() == fence)
    ]
    # Open gaps first, the fullest need first; filled ones after.
    gaps.sort(key=lambda v: (v["state"] != "open", -v["remaining"], v["company"]))
    cards = _current_cards(conn, date.today().isoformat())
    seen_row = conn.execute(
        "SELECT seen_notices_at FROM users WHERE email=?", (user["email"],)
    ).fetchone()
    seen = (seen_row["seen_notices_at"] if seen_row else None) or ""
    for x in gaps + cards:
        x["unread"] = str(x.get("created_at") or "") > seen
    unread = sum(1 for g in gaps if g["unread"] and g["state"] == "open") + sum(
        1 for c in cards if c["unread"]
    )
    return {"gaps": gaps, "rate_cards": cards, "unread": unread, "zone": fence}


@router.get("/feed")
def notices_feed(user: dict = Depends(get_current_user)) -> dict:
    with get_connection() as conn:
        return _feed(conn, user)


@router.post("/feed/seen")
def notices_seen(user: dict = Depends(get_current_user)) -> dict:
    """Everything up to now is read. Any signed-in user, for themselves only."""
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET seen_notices_at=datetime('now') WHERE email=?", (user["email"],)
        )
        conn.commit()
    return {"ok": True}
