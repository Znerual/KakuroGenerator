"""OAuth flows with mocked providers; Apple's key set is served from a local test key."""

import json
import sys
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from kakuro.models import User

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def apple(client, monkeypatch):
    import kakuro.config as config

    monkeypatch.setattr(config, "APPLE_CLIENT_ID", "com.example.kakuro")
    for name in ("APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY"):
        monkeypatch.setattr(config, name, "x")
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda self: {"keys": [jwk]})

    res = client.get("/auth/oauth/apple", follow_redirects=False)
    assert res.status_code in (302, 307), res.text
    query = parse_qs(urlparse(res.headers["location"]).query)
    return {"state": query["state"][0], "nonce": query["nonce"][0], "cookie": res.headers["set-cookie"]}


def token(nonce, key=KEY, **overrides):
    claims = {"iss": "https://appleid.apple.com", "aud": "com.example.kakuro", "sub": "apple-1",
              "email": "person@example.com", "email_verified": "true", "nonce": nonce,
              "iat": int(time.time()), "exp": int(time.time()) + 600}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def callback(client, apple, id_token, state=None):
    return client.post("/auth/apple/callback",
                       data={"id_token": id_token, "code": "c", "state": state or apple["state"]})


def test_apple_form_post_logs_in(client, apple):
    res = callback(client, apple, token(apple["nonce"]))
    assert res.status_code == 200, res.text
    assert res.json()["user"]["email"] == "person@example.com"


def test_apple_state_cookie_survives_cross_site_post(apple):
    cookie = apple["cookie"].lower()
    assert "samesite=none" in cookie and "secure" in cookie and "httponly" in cookie


@pytest.mark.parametrize("overrides", [
    {"key": OTHER_KEY}, {"aud": "com.example.other"}, {"iss": "https://evil.example"},
    {"exp": int(time.time()) - 60}, {"nonce": "replayed"},
], ids=["signature", "audience", "issuer", "expired", "nonce"])
def test_apple_rejects_bad_token(client, db, apple, overrides):
    nonce = overrides.pop("nonce", apple["nonce"])
    assert callback(client, apple, token(nonce, **overrides)).status_code == 400
    assert db.query(User).count() == 0


def test_apple_rejects_wrong_state(client, apple):
    assert callback(client, apple, token(apple["nonce"]), state="forged").status_code == 400


def test_apple_unverified_email_is_not_linked(client, db, apple, make_user):
    make_user(email="person@example.com")
    res = callback(client, apple, token(apple["nonce"], email_verified="false"))
    assert res.status_code == 409
    assert db.query(User).one().oauth_id is None


def provider_login(client, monkeypatch, provider, verified, email="person@example.com"):
    from kakuro.routes import auth_routes

    async def info(request):
        return {"email": email, "email_verified": verified, "name": "P",
                "oauth_id": f"{provider}-1", "provider": provider}

    real = sys.modules[auth_routes.router.routes[0].endpoint.__module__]
    monkeypatch.setattr(real, f"get_{provider}_user_info", info)
    return client.get(f"/auth/{provider}/callback")


def test_facebook_email_is_not_linked_to_existing_account(client, db, make_user, monkeypatch):
    make_user(email="person@example.com")
    assert provider_login(client, monkeypatch, "facebook", False).status_code == 409
    assert db.query(User).one().oauth_provider is None


def test_verified_google_email_takes_over_unproven_account(client, db, make_user, monkeypatch):
    squatter = make_user(email="person@example.com", email_verified=False)
    assert provider_login(client, monkeypatch, "google", True).status_code == 200
    db.refresh(squatter)
    assert (squatter.oauth_provider, squatter.password_hash) == ("google", None)


def test_provider_without_email_is_refused(client, monkeypatch):
    assert provider_login(client, monkeypatch, "facebook", False, email=None).status_code == 400


def test_google_login_redirects_with_state(client, monkeypatch):
    from authlib.integrations.starlette_client import OAuth
    import kakuro.config as config
    from kakuro.routes import auth_routes

    start = next(r.endpoint for r in auth_routes.router.routes if r.path == "/auth/oauth/{provider}")
    module = sys.modules[start.__globals__["get_oauth_authorize_redirect"].__module__]
    fake = OAuth()
    fake.register(name="google", client_id="id", client_secret="s", authorize_url="https://idp.example/auth")
    monkeypatch.setattr(module, "oauth", fake)
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "s")
    res = client.get("/auth/oauth/google", follow_redirects=False)
    assert res.status_code == 302
    assert "state=" in res.headers["location"]
