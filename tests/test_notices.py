"""Notices: rider gaps by company/store with a live fill count, and rate cards,
posted from the console and read in the app (zone-fenced, with an unread badge)."""

from __future__ import annotations

import io
from datetime import date, timedelta

from tests.test_recruiter import _ADMIN, _RECRUITER, _login, client  # noqa: F401


def _hub(db, company, hub, zone):
    db.execute(
        "INSERT INTO company_hubs (company, hub, zone) VALUES (?,?,?) "
        "ON CONFLICT(company, hub) DO UPDATE SET zone=excluded.zone",
        (company, hub, zone),
    )
    db.commit()


def test_a_gap_fills_as_riders_are_onboarded_there(db, client):  # noqa: F811
    _hub(db, "Jiffy", "Salt Lake", "North")
    db.execute("UPDATE users SET zone='North' WHERE email=?", (_RECRUITER[0],))
    db.commit()
    admin, rec = _login(client, _ADMIN), _login(client, _RECRUITER)
    r = client.post(
        "/api/notices/vacancies",
        json={"company": "Jiffy", "hub": "Salt Lake", "riders_needed": 3, "joining_bonus": 500},
        headers=admin,
    )
    assert r.status_code == 201, r.text
    gap = r.json()
    assert gap["zone"] == "North" and gap["remaining"] == 3 and gap["joining_bonus"] == 500.0

    feed = client.get("/api/notices/feed", headers=rec).json()
    assert [g["id"] for g in feed["gaps"]] == [gap["id"]] and feed["unread"] == 1

    # Two riders at that store (one with two ids counts once), one elsewhere.
    a = client.post(
        "/api/riders", json={"company": "Jiffy", "name": "Gap One", "hub": "Salt Lake"}, headers=rec
    ).json()
    client.post(
        "/api/riders",
        json={
            "company": "Jiffy",
            "name": "Gap One",
            "hub": "salt lake",
            "person_id": a["person_id"],
        },
        headers=rec,
    )
    client.post(
        "/api/riders", json={"company": "Jiffy", "name": "Gap Two", "hub": "Salt Lake"}, headers=rec
    )
    client.post(
        "/api/riders", json={"company": "Jiffy", "name": "Elsewhere", "hub": "Behala"}, headers=rec
    )
    g = client.get("/api/notices/feed", headers=rec).json()["gaps"][0]
    assert (g["filled"], g["remaining"], g["state"]) == (2, 1, "open")

    # Read: badge clears.
    assert client.post("/api/notices/feed/seen", headers=rec).status_code == 200
    assert client.get("/api/notices/feed", headers=rec).json()["unread"] == 0


def test_zone_fence_and_all_zones(db, client):  # noqa: F811
    db.execute("UPDATE users SET zone='South' WHERE email=?", (_RECRUITER[0],))
    db.commit()
    _hub(db, "Jiffy", "Salt Lake", "North")
    admin, rec = _login(client, _ADMIN), _login(client, _RECRUITER)
    client.post(
        "/api/notices/vacancies",
        json={"company": "Jiffy", "hub": "Salt Lake", "riders_needed": 2},
        headers=admin,
    )
    r = client.post(
        "/api/notices/vacancies", json={"company": "Zomato", "riders_needed": 5}, headers=admin
    )
    assert r.status_code == 400  # no store: a zone has to be chosen
    client.post(
        "/api/notices/vacancies",
        json={"company": "Zomato", "zone": "All", "riders_needed": 5},
        headers=admin,
    )
    seen = {g["company"] for g in client.get("/api/notices/feed", headers=rec).json()["gaps"]}
    assert seen == {"Zomato"}  # the North store's gap is not South's business


def test_closed_and_expired_gaps_leave_the_app(db, client):  # noqa: F811
    admin, rec = _login(client, _ADMIN), _login(client, _RECRUITER)
    g1 = client.post(
        "/api/notices/vacancies",
        json={"company": "Zomato", "zone": "All", "riders_needed": 1},
        headers=admin,
    ).json()
    client.post(
        "/api/notices/vacancies",
        json={
            "company": "Zomato",
            "zone": "All",
            "riders_needed": 1,
            "closes_on": (date.today() - timedelta(days=1)).isoformat(),
        },
        headers=admin,
    )
    r = client.patch(f"/api/notices/vacancies/{g1['id']}", json={"status": "closed"}, headers=admin)
    assert r.json()["state"] == "closed"
    assert client.get("/api/notices/feed", headers=rec).json()["gaps"] == []
    assert (
        client.post(
            "/api/notices/vacancies",
            json={"company": "Zomato", "zone": "All", "riders_needed": 1},
            headers=rec,
        ).status_code
        == 403
    )


def test_rate_cards_are_versioned_and_carry_a_file(db, client):  # noqa: F811
    admin, rec = _login(client, _ADMIN), _login(client, _RECRUITER)
    old = client.post(
        "/api/notices/rate-cards",
        json={
            "company": "Jiffy",
            "effective_from": "2026-01-01",
            "lines": [{"label": "Per order", "amount": 22, "unit": "per order"}],
        },
        headers=admin,
    ).json()
    new = client.post(
        "/api/notices/rate-cards",
        json={
            "company": "Jiffy",
            "lines": [
                {"label": "Per order", "amount": 25, "unit": "per order"},
                {"label": "Weekly incentive", "amount": 500, "note": "at 150 orders"},
            ],
            "notes": "Rain: +₹5 an order",
        },
        headers=admin,
    ).json()
    future = client.post(
        "/api/notices/rate-cards",
        json={
            "company": "Jiffy",
            "effective_from": (date.today() + timedelta(days=10)).isoformat(),
            "lines": [{"label": "Per order", "amount": 30}],
        },
        headers=admin,
    ).json()
    cards = client.get("/api/notices/feed", headers=rec).json()["rate_cards"]
    assert [c["id"] for c in cards] == [new["id"]]
    assert (
        cards[0]["lines"][0]["amount"] == 25.0 and cards[0]["lines"][1]["note"] == "at 150 orders"
    )
    assert {
        c["id"] for c in client.get("/api/notices/rate-cards?history=1", headers=admin).json()
    } >= {old["id"], new["id"], future["id"]}
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    r = client.post(
        f"/api/notices/rate-cards/{new['id']}/file",
        files={"file": ("card.png", io.BytesIO(png), "image/png")},
        headers=admin,
    )
    assert r.status_code == 200 and r.json()["has_file"] is True
    got = client.get(f"/api/notices/rate-cards/{new['id']}/file", headers=rec)
    assert got.status_code == 200 and got.content == png
