"""Tests for first-time tutorial persistence in /data.js, /api/me, and POST /api/me/tour."""
from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from app import api, db
from app.auth import Throttle, create_user
from app.prefs import default_settings


def _demo_user(client: TestClient) -> dict:
    res = client.get("/data.js")
    assert res.status_code == 200
    m = re.search(r"window\.DEMO_USER = (\{.*\});", res.text)
    assert m, "DEMO_USER missing from /data.js"
    return json.loads(m.group(1))


def test_tour_seen_defaults_false_and_persists_per_user(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_DB", str(tmp_path / "t.db"))
    monkeypatch.setattr(api, "throttle", Throttle())

    conn = db.connect(tmp_path / "t.db")
    alice = create_user(conn, "alice", "alice-password")
    bob = create_user(conn, "bob", "bob-password")
    db.save_preferences(conn, default_settings(), "ML", alice)
    db.save_preferences(conn, default_settings(), "ML", bob)

    # Unauthenticated request rejected.
    anon = TestClient(api.app)
    assert anon.post("/api/me/tour", json={"seen": True}).status_code == 401

    client_a = TestClient(api.app)
    assert client_a.post("/api/auth/login", json={"username": "alice", "password": "alice-password"}).status_code == 200
    assert client_a.get("/api/me").json()["tourSeen"] is False
    assert _demo_user(client_a)["tourSeen"] is False

    # Completing or skipping persists for Alice only.
    res = client_a.post("/api/me/tour", json={"seen": True})
    assert res.status_code == 200 and res.json() == {"ok": True, "tourSeen": True}
    assert client_a.get("/api/me").json()["tourSeen"] is True
    assert _demo_user(client_a)["tourSeen"] is True

    client_b = TestClient(api.app)
    assert client_b.post("/api/auth/login", json={"username": "bob", "password": "bob-password"}).status_code == 200
    assert client_b.get("/api/me").json()["tourSeen"] is False
    assert _demo_user(client_b)["tourSeen"] is False

    # Resetting seen=False also persists.
    res2 = client_a.post("/api/me/tour", json={"seen": False})
    assert res2.status_code == 200 and res2.json() == {"ok": True, "tourSeen": False}
    assert client_a.get("/api/me").json()["tourSeen"] is False
    assert _demo_user(client_a)["tourSeen"] is False
