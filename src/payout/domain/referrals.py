"""Rider referrals.

A rider (the *referrer*) brings a new rider in; the recruiter records it
when onboarding.

**The rule (from December 2026):** the referrer earns **₹250 for each week
in which the new rider earns at least ₹4,000, for any four such weeks** — up
to ₹1,000 in all. A week that falls short is not held against anybody: the
referral stays open and the next weeks are watched, however long it takes to
reach four. Weeks run Monday to Sunday, counted from the first Monday on or
after the day the new rider joined. A week's earnings are the new rider's
gross payouts across every company, each payout spread evenly over the days
of its cycle (so a monthly or slot cycle counts the right share in each week).

Each ₹250 is credited as an ADJUSTMENT in the referrer's payout, right before
settlement, so it rides out with that release. A referrer who is not in a
payout when a week qualifies is paid at the next payout they do appear in,
every week owed at once. Dry runs show it and roll back like everything else.
A late payout file can still lift an earlier short week over ₹4,000; it is
then paid too, so long as four weeks have not been paid yet.

Referrals that had already started paying under the old rule (₹1,000 in two
₹500 instalments after four weeks) finish under it; ``weeks_paid`` is NULL
for those and set for the new ones.
"""

from __future__ import annotations

from datetime import date, timedelta

from payout.domain.adjustments import post_adjustment

WEEKS = 4  # qualifying weeks paid, at most
WEEK_BONUS_PAISE = 25_000  # ₹250 a qualifying week
WEEK_MIN_EARNING_PAISE = 400_000  # ₹4,000 earned in that week
BONUS_PAISE = WEEKS * WEEK_BONUS_PAISE  # ₹1,000 at most

# Old rule, kept only to finish referrals already part-paid under it.
QUALIFY_DAYS = 28
OLD_INSTALLMENTS = 2
OLD_INSTALLMENT_PAISE = 50_000

# Names the API has always exposed.
INSTALLMENTS = WEEKS
INSTALLMENT_PAISE = WEEK_BONUS_PAISE


class ReferralError(ValueError):
    """The referral cannot be recorded; the message says why."""


def create_referral(
    conn, *, new_person_id: int, referrer_person_id: int, company: str | None, created_by: str
) -> dict:
    if new_person_id == referrer_person_id:
        raise ReferralError("A rider cannot refer themselves")
    for pid, what in ((new_person_id, "new rider"), (referrer_person_id, "referrer")):
        if not conn.execute("SELECT 1 FROM person_registry WHERE person_id=?", (pid,)).fetchone():
            raise ReferralError(f"Unknown {what} (person {pid})")
    if conn.execute("SELECT 1 FROM referrals WHERE new_person_id=?", (new_person_id,)).fetchone():
        raise ReferralError("This rider already has a referrer on file")
    cur = conn.execute(
        "INSERT INTO referrals (new_person_id, referrer_person_id, company, created_by, "
        "weeks_paid) VALUES (?,?,?,?, '')",
        (new_person_id, referrer_person_id, company, created_by),
    )
    return get_referral(conn, cur.lastrowid)


def get_referral(conn, referral_id: int) -> dict:
    return dict(conn.execute(_SELECT + " WHERE r.id=?", (referral_id,)).fetchone())


_SELECT = (
    "SELECT r.id, r.new_person_id, np.display_name AS new_name, "
    "       r.referrer_person_id, rp.display_name AS referrer_name, r.company, "
    "       r.created_by, r.created_at, r.qualified_on, r.installments_paid, "
    "       r.last_paid_cycle_end, r.status, r.note, r.weeks_paid "
    "FROM referrals r "
    "JOIN person_registry np ON np.person_id = r.new_person_id "
    "JOIN person_registry rp ON rp.person_id = r.referrer_person_id"
)


def list_referrals(
    conn, *, person_id: int | None = None, status: str | None = None, created_by: str | None = None
) -> list[dict]:
    where: list[str] = []
    params: list[object] = []
    if person_id is not None:
        where.append("(r.new_person_id=? OR r.referrer_person_id=?)")
        params += [person_id, person_id]
    if status:
        where.append("r.status=?")
        params.append(status)
    if created_by:
        where.append("r.created_by=?")
        params.append(created_by)
    sql = _SELECT + ((" WHERE " + " AND ".join(where)) if where else "") + " ORDER BY r.id DESC"
    return [dict(x) for x in conn.execute(sql, params).fetchall()]


def _onboarded_on(conn, person_id: int) -> date | None:
    """When the new rider joined: their earliest rider row."""
    row = conn.execute(
        "SELECT MIN(created_at) AS c FROM rider_master WHERE person_id=?", (person_id,)
    ).fetchone()
    if not row or not row["c"]:
        return None
    try:
        return date.fromisoformat(str(row["c"])[:10])
    except ValueError:
        return None


def weeks_since(joined: date, as_of: date) -> list[tuple[date, date]]:
    """Every whole Monday–Sunday week from the first Monday on or after the
    day the rider joined up to ``as_of``. Week n of the list is week n."""
    first = joined + timedelta(days=(7 - joined.weekday()) % 7)
    out = []
    ws = first
    while ws + timedelta(days=6) <= as_of:
        out.append((ws, ws + timedelta(days=6)))
        ws += timedelta(weeks=1)
    return out


def _payouts(conn, person_id: int) -> list[tuple[date, date, int]]:
    rows = []
    for t in conn.execute(
        "SELECT amount, cycle_start, cycle_end FROM transactions "
        "WHERE person_id=? AND event_type='PAYOUT' AND amount > 0",
        (person_id,),
    ).fetchall():
        try:
            cs = date.fromisoformat(str(t["cycle_start"])[:10])
            ce = date.fromisoformat(str(t["cycle_end"])[:10])
        except ValueError:
            continue
        if ce >= cs:
            rows.append((cs, ce, int(t["amount"])))
    return rows


def _earned(payouts: list[tuple[date, date, int]], start: date, end: date) -> int:
    total = 0.0
    for cs, ce, amount in payouts:
        overlap = (min(ce, end) - max(cs, start)).days + 1
        if overlap > 0:
            total += amount * overlap / ((ce - cs).days + 1)
    return int(round(total))


def week_earnings(conn, person_id: int, start: date, end: date) -> int:
    """Gross payouts (paise) the rider earned in [start, end], every company.
    A payout covering a longer cycle counts in proportion to its days in the
    week."""
    return _earned(_payouts(conn, person_id), start, end)


def week_status(conn, referral: dict, as_of: date) -> list[dict]:
    """Every whole week since the rider joined: dates, earnings, paid or not,
    and whether it qualifies (₹4,000+)."""
    joined = _onboarded_on(conn, referral["new_person_id"])
    if joined is None:
        return []
    paid = _weeks_paid(referral)
    payouts = _payouts(conn, referral["new_person_id"])
    out = []
    for n, (ws, we) in enumerate(weeks_since(joined, as_of), 1):
        earned = _earned(payouts, ws, we)
        out.append(
            {
                "week": n,
                "start": ws.isoformat(),
                "end": we.isoformat(),
                "earned": earned,
                "paid": n in paid,
                "qualifies": earned >= WEEK_MIN_EARNING_PAISE,
            }
        )
    return out


def _weeks_paid(referral: dict) -> set[int]:
    raw = referral.get("weeks_paid") or ""
    return {int(x) for x in raw.split(",") if x.strip().isdigit()}


def _old_rule(referral: dict) -> bool:
    """Part-paid under the two-instalment rule before weeks were tracked."""
    return referral.get("weeks_paid") is None and (referral.get("installments_paid") or 0) > 0


def qualification_date(conn, referral: dict, as_of: date) -> date | None:
    """Old rule only: the date the new rider completed four weeks."""
    if referral.get("qualified_on"):
        return date.fromisoformat(referral["qualified_on"])
    start = _onboarded_on(conn, referral["new_person_id"])
    if start is None:
        return None
    due = start + timedelta(days=QUALIFY_DAYS)
    if due > as_of:
        return None
    if not conn.execute(
        "SELECT 1 FROM rider_master WHERE person_id=? AND is_active=1",
        (referral["new_person_id"],),
    ).fetchone():
        return None
    return due


def _pay_old(conn, ref, *, referrer_person_id, company, end, created_by) -> list[dict]:
    end_iso = end.isoformat()
    if ref["installments_paid"] >= OLD_INSTALLMENTS:
        return []
    if ref["last_paid_cycle_end"] and ref["last_paid_cycle_end"] >= end_iso:
        return []
    q = qualification_date(conn, ref, end)
    if q is None:
        return []
    n = ref["installments_paid"] + 1
    post_adjustment(
        conn,
        referrer_person_id,
        OLD_INSTALLMENT_PAISE,
        f"Referral bonus {n}/{OLD_INSTALLMENTS} — {ref['new_name']} completed four weeks",
        created_by,
        company=company,
    )
    conn.execute(
        "UPDATE referrals SET installments_paid=?, last_paid_cycle_end=?, qualified_on=?, "
        "status=? WHERE id=?",
        (n, end_iso, q.isoformat(), "paid" if n >= OLD_INSTALLMENTS else "paying", ref["id"]),
    )
    return [
        {
            "referral_id": ref["id"],
            "new_person_id": ref["new_person_id"],
            "new_name": ref["new_name"],
            "installment": n,
            "amount": OLD_INSTALLMENT_PAISE,
        }
    ]


def pay_installments(
    conn, *, referrer_person_id: int, company: str, cycle_start, cycle_end, created_by: str
) -> list[dict]:
    """Called by the engine for a rider being paid at ``company`` this cycle.
    Credits ₹250 for every week of every referral of theirs that now
    qualifies and has not been paid, and returns
    [{referral_id, new_person_id, new_name, installment (= week), amount}]."""
    end = cycle_end if isinstance(cycle_end, date) else date.fromisoformat(str(cycle_end)[:10])
    end_iso = end.isoformat()
    paid: list[dict] = []
    for ref in list_referrals(conn, person_id=referrer_person_id):
        if ref["referrer_person_id"] != referrer_person_id:
            continue
        if ref["status"] in ("paid", "void", "closed"):
            continue
        if _old_rule(ref):
            paid += _pay_old(
                conn,
                ref,
                referrer_person_id=referrer_person_id,
                company=company,
                end=end,
                created_by=created_by,
            )
            continue
        weeks = week_status(conn, ref, end)
        if not weeks:
            continue
        done = _weeks_paid(ref)
        for w in weeks:
            if len(done) >= WEEKS:
                break
            if w["paid"] or not w["qualifies"]:
                continue
            n = len(done) + 1
            ws = date.fromisoformat(w["start"])
            post_adjustment(
                conn,
                referrer_person_id,
                WEEK_BONUS_PAISE,
                f"Referral bonus {n}/{WEEKS} — for {ref['new_name']}, who earned "
                f"₹{w['earned'] / 100:,.0f} in the week of {ws.day} {ws:%b}",
                created_by,
                company=company,
            )
            done.add(w["week"])
            paid.append(
                {
                    "referral_id": ref["id"],
                    "new_person_id": ref["new_person_id"],
                    "new_name": ref["new_name"],
                    "installment": n,
                    "week_start": w["start"],
                    "earned": w["earned"],
                    "amount": WEEK_BONUS_PAISE,
                }
            )
        # No deadline: a referral stays open until four weeks have paid.
        status = "paid" if len(done) >= WEEKS else ("paying" if done else "open")
        conn.execute(
            "UPDATE referrals SET weeks_paid=?, installments_paid=?, status=?, "
            "last_paid_cycle_end=? WHERE id=?",
            (
                ",".join(str(x) for x in sorted(done)),
                len(done),
                status,
                end_iso if len(done) > len(_weeks_paid(ref)) else ref["last_paid_cycle_end"],
                ref["id"],
            ),
        )
    return paid


_CLOSED = ("paid", "void", "closed")


def money_summary(conn, as_of: date) -> dict:
    """Every referral with what it has paid, what is due now and what it can
    still pay, for the Money → Referrals page. Money in paise.

    * ``paid_out`` — bonuses already credited (weeks paid × ₹250, or
      instalments × ₹500 for a referral still on the old rule).
    * ``due_now`` — qualifying weeks completed but not paid yet. They go out
      with the referrer's next payout (or the next one they appear in).
    * ``still_possible`` — what is left under the cap if the new rider keeps
      earning; zero once a referral is paid in full, voided or closed.

    ``ledger_paid`` is the sum of referral-bonus adjustments in the ledger,
    so the two can be checked against each other.
    """
    names = {
        (u["email"] or "").lower(): (u["display_name"] or u["email"])
        for u in conn.execute("SELECT email, display_name FROM users").fetchall()
    }
    rows = []
    for ref in list_referrals(conn):
        open_ = ref["status"] not in _CLOSED
        if _old_rule(ref):
            n = int(ref["installments_paid"] or 0)
            paid = n * OLD_INSTALLMENT_PAISE
            cap = OLD_INSTALLMENTS * OLD_INSTALLMENT_PAISE
            due = (
                OLD_INSTALLMENT_PAISE
                if open_ and n < OLD_INSTALLMENTS and qualification_date(conn, ref, as_of)
                else 0
            )
            weeks_paid, weeks_elapsed, weeks_qualifying = n, None, None
            rule = f"Old rule: {OLD_INSTALLMENTS} × ₹{OLD_INSTALLMENT_PAISE // 100}"
        else:
            weeks = week_status(conn, ref, as_of)
            done = _weeks_paid(ref)
            paid = len(done) * WEEK_BONUS_PAISE
            cap = BONUS_PAISE
            waiting = [w for w in weeks if w["qualifies"] and not w["paid"]]
            due = min(WEEKS - len(done), len(waiting)) * WEEK_BONUS_PAISE if open_ else 0
            weeks_paid = len(done)
            weeks_elapsed = len(weeks)
            weeks_qualifying = sum(1 for w in weeks if w["qualifies"])
            rule = f"₹{WEEK_BONUS_PAISE // 100} a week, {WEEKS} weeks"
        still = max(0, cap - paid - due) if open_ else 0
        rows.append(
            {
                "id": ref["id"],
                "new_person_id": ref["new_person_id"],
                "new_name": ref["new_name"],
                "referrer_person_id": ref["referrer_person_id"],
                "referrer_name": ref["referrer_name"],
                "company": ref["company"] or "",
                "created_on": str(ref["created_at"] or "")[:10],
                "created_by": names.get((ref["created_by"] or "").lower(), ref["created_by"] or ""),
                "status": ref["status"],
                "rule": rule,
                "weeks_paid": weeks_paid,
                "weeks_elapsed": weeks_elapsed,
                "weeks_qualifying": weeks_qualifying,
                "last_paid_cycle_end": ref["last_paid_cycle_end"],
                "paid_out": paid,
                "due_now": due,
                "still_possible": still,
            }
        )
    ledger = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS s FROM transactions "
        "WHERE event_type='ADJUSTMENT' AND remarks LIKE 'Referral bonus%'"
    ).fetchone()["s"]
    by_referrer: dict[int, dict] = {}
    for r in rows:
        x = by_referrer.setdefault(
            r["referrer_person_id"],
            {
                "referrer_person_id": r["referrer_person_id"],
                "referrer_name": r["referrer_name"],
                "referrals": 0,
                "paid_out": 0,
                "due_now": 0,
                "still_possible": 0,
            },
        )
        x["referrals"] += 1
        for k in ("paid_out", "due_now", "still_possible"):
            x[k] += r[k]
    return {
        "totals": {
            "referrals": len(rows),
            "open": sum(1 for r in rows if r["status"] not in _CLOSED),
            "completed": sum(1 for r in rows if r["status"] == "paid"),
            "void": sum(1 for r in rows if r["status"] in ("void", "closed")),
            "paid_out": sum(r["paid_out"] for r in rows),
            "due_now": sum(r["due_now"] for r in rows),
            "still_possible": sum(r["still_possible"] for r in rows),
            "ledger_paid": int(ledger or 0),
        },
        "referrers": sorted(
            by_referrer.values(), key=lambda x: (-x["paid_out"] - x["due_now"], x["referrer_name"])
        ),
        "referrals": rows,
    }
