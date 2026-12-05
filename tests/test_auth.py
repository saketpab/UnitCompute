"""Exercise FastAPI's Auth boundary without a real Supabase account."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from auth import SupabaseAuth, get_auth, router

ORIGIN = "https://abcdefghijklmnopqrst.supabase.co"
KEY = "sb_publishable_test-not-live"
USER_ID = "37bdbebe-e7ba-414a-93ac-704ffdb6933e"
USER = {"id": USER_ID, "email": "me@example.org", "role": "authenticated"}
TOKENS = {
    "access_token": "header.claims.signature",
    "token_type": "bearer",
    "expires_in": 3600,
    "refresh_token": "refresh-token-value",
}
BEARER = {"Authorization": "Bearer header.claims.signature"}


@pytest.fixture
def make_client():
    def factory(handler):
        requests = []

        def collect(request):
            requests.append(request)
            assert request.url.host == "abcdefghijklmnopqrst.supabase.co"
            assert request.headers["apikey"] == KEY
            return handler(request)

        app = FastAPI()
        app.include_router(router)
        provider = SupabaseAuth(ORIGIN, KEY, httpx.MockTransport(collect))
        app.dependency_overrides[get_auth] = lambda: provider
        return TestClient(app), requests

    return factory


def test_signup_confirmation_without_session(make_client):
    client, seen = make_client(lambda _: httpx.Response(200, json=USER))
    response = client.post(
        "/api/auth/signup", json={"email": " me@example.org ", "password": "password4signup"},
    )
    assert response.status_code == 202
    assert response.json() == {"session": None, "email_confirmation_required": True}
    assert response.headers["Cache-Control"] == "no-store"
    assert seen[0].url.path == "/auth/v1/signup"
    assert json.loads(seen[0].content) == {"email": "me@example.org", "password": "password4signup"}


def test_signup_handles_immediate_session_and_drops_extra_fields(make_client):
    client, _ = make_client(lambda _: httpx.Response(200, json={**TOKENS, "user": USER}))
    response = client.post(
        "/api/auth/signup", json={"email": "me@example.org", "password": "password4signup"},
    )
    assert response.status_code == 202
    assert response.json() == {"session": TOKENS, "email_confirmation_required": False}


def test_already_registered_is_indistinguishable_from_confirmation(make_client):
    client, _ = make_client(lambda _: httpx.Response(
        422, json={"error_code": "user_already_exists", "message": "Private provider detail"},
    ))
    response = client.post(
        "/api/auth/signup", json={"email": "me@example.org", "password": "password4signup"},
    )
    assert response.status_code == 202
    assert response.json() == {"session": None, "email_confirmation_required": True}


@pytest.mark.parametrize(
    ("endpoint", "grant", "payload"),
    [
        ("login", "password", {"email": "me@example.org", "password": "correct"}),
        ("refresh", "refresh_token", {"refresh_token": "initial-token"}),
    ],
)
def test_token_grants(make_client, endpoint, grant, payload):
    client, seen = make_client(lambda _: httpx.Response(200, json={**TOKENS, "user": USER}))
    response = client.post(f"/api/auth/{endpoint}", json=payload)
    assert response.status_code == 200
    assert response.json() == TOKENS
    assert response.headers["Cache-Control"] == "no-store"
    assert seen[0].url.path == "/auth/v1/token"
    assert seen[0].url.params["grant_type"] == grant
    assert "Authorization" not in seen[0].headers
    assert json.loads(seen[0].content) == payload


def test_bad_login_returns_generic_error_without_leaking_provider_response(make_client):
    secret_detail = "private provider failure"
    client, _ = make_client(lambda _: httpx.Response(400, json={"msg": secret_detail}))
    response = client.post("/api/auth/login", json={"email": "me@example.org", "password": "wrong"})
    assert response.status_code == 401 and secret_detail not in response.text
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_request_validation_never_echoes_password_values(make_client):
    client, seen = make_client(lambda _: httpx.Response(500))
    response = client.post(
        "/api/auth/login", json={"email": "me@example.org", "password": ["must-not-echo"]},
    )
    assert response.status_code == 422 and "must-not-echo" not in response.text
    assert not seen


def test_verified_identity_uses_configured_issuer_and_trusted_user_id(make_client):
    client, seen = make_client(lambda _: httpx.Response(200, json={
        **USER, "iss": "attacker-controlled", "user_metadata": {"full_name": "Test User"},
    }))
    response = client.get("/api/auth/me", headers=BEARER)
    assert response.status_code == 200
    assert response.json() == {
        "issuer": f"{ORIGIN}/auth/v1",
        "subject": USER_ID,
        "email": "me@example.org",
        "name": "Test User",
    }
    assert seen[0].url.path == "/auth/v1/user"
    assert seen[0].headers["Authorization"] == BEARER["Authorization"]


@pytest.mark.parametrize("header", [None, "Basic xyz", "Bearer bad token"])
def test_invalid_local_bearer_never_reaches_provider(make_client, header):
    client, seen = make_client(lambda _: httpx.Response(500))
    response = client.get("/api/auth/me", headers={"Authorization": header} if header else {})
    assert response.status_code == 401
    assert not seen


@pytest.mark.parametrize(
    ("provider_status", "provider_body", "expected"),
    [
        (401, {"msg": "Token was signed by another issuer"}, 401),
        (200, {**USER, "is_anonymous": True}, 401),
        (200, {**USER, "role": "service_role"}, 401),
        (200, {**USER, "id": None}, 503),
        (429, {"msg": "rate limit"}, 429),
        (503, {"msg": "Internal details"}, 503),
    ],
)
def test_provider_rejection_and_invalid_identity_fail_closed(make_client, provider_status, provider_body, expected):
    client, _ = make_client(lambda _: httpx.Response(provider_status, json=provider_body))
    assert client.get("/api/auth/me", headers=BEARER).status_code == expected


def test_logout_only_revokes_the_current_session(make_client):
    client, seen = make_client(lambda _: httpx.Response(204))
    response = client.post("/api/auth/logout", headers=BEARER)
    assert response.status_code == 204 and not response.content
    assert response.headers["Cache-Control"] == "no-store"
    assert seen[0].url.path == "/auth/v1/logout"
    assert seen[0].url.params["scope"] == "local"
    assert seen[0].headers["Authorization"] == BEARER["Authorization"]


def test_transport_errors_are_sanitized(make_client):
    def offline(request):
        raise httpx.ReadTimeout("private infrastructure detail", request=request)

    client, _ = make_client(offline)
    response = client.get("/api/auth/me", headers=BEARER)
    assert response.status_code == 503
    assert "private infrastructure" not in response.text


def test_malformed_session_is_not_returned(make_client):
    client, _ = make_client(lambda _: httpx.Response(200, json={**TOKENS, "expires_in": "3600"}))
    response = client.post("/api/auth/refresh", json={"refresh_token": "initial-token"})
    assert response.status_code == 503
    assert TOKENS["refresh_token"] not in response.text


@pytest.mark.parametrize(
    ("origin", "key"),
    [
        ("https://abcdefghijklmnopqrst.supabase.co.evil.org", KEY),
        ("http://abcdefghijklmnopqrst.supabase.co", KEY),
        (f"{ORIGIN}/some/path", KEY),
        (ORIGIN, "sb_secret_not-for-browser"),
    ],
)
def test_bad_host_or_nonpublishable_key_fails_closed(monkeypatch, origin, key):
    monkeypatch.setenv("SUPABASE_URL", origin)
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", key)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/auth/me", headers=BEARER)
    assert response.status_code == 503

@pytest.mark.parametrize("code, expected", [("refresh_token_not_found", 401), ("session_not_found", 401), ("unknown", 503)])
def test_rejected_refresh_distinguishes_missing_session_from_service_error(make_client, code, expected):
    client, _ = make_client(lambda _: httpx.Response(404, json={"error_code": code}))
    response = client.post("/api/auth/refresh", json={"refresh_token": "revoked-token"})
    assert response.status_code == expected
