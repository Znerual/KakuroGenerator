"""Google and Apple sign-in as a browser sees it: buttons, callbacks and token hand-over."""

from pathlib import Path

import pytest

from kakuro.models import User
from tests.test_frontend_escaping import html_written, pytestmark as needs_node
from tests.test_security_oauth import apple, callback, token  # noqa: F401  (apple is a fixture)

BROWSER = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def no_providers(monkeypatch):
    import kakuro.config as config

    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "APPLE_CLIENT_ID",
                 "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY"):
        monkeypatch.setattr(config, name, None)
    return config


@pytest.fixture
def google(client, no_providers, monkeypatch):
    """Google configured, with the provider's side of the exchange replaced."""
    from kakuro.routes import auth_routes

    monkeypatch.setattr(no_providers, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(no_providers, "GOOGLE_CLIENT_SECRET", "secret")
    start = next(r.endpoint for r in auth_routes.router.routes if r.path == "/auth/google/callback")
    info = {"email": "g@example.com", "name": "G", "oauth_id": "g-1", "email_verified": True,
            "provider": "google"}

    async def user_info(request):
        return None if "error" in request.query_params else info

    monkeypatch.setitem(start.__globals__, "get_google_user_info", user_info)
    return info


def test_info_lists_only_configured_providers(client, no_providers, monkeypatch):
    assert client.get("/info").json()["oauthProviders"] == []
    monkeypatch.setattr(no_providers, "GOOGLE_CLIENT_ID", "id")
    assert client.get("/info").json()["oauthProviders"] == []
    monkeypatch.setattr(no_providers, "GOOGLE_CLIENT_SECRET", "secret")
    assert client.get("/info").json()["oauthProviders"] == ["google"]


def test_browser_callback_hands_tokens_over_once_without_url(client, db, google):
    res = client.get("/auth/google/callback?code=c", headers=BROWSER, follow_redirects=False)
    assert (res.status_code, res.headers["location"]) == (303, "/?oauth=success")
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/auth/oauth/session" in cookie

    res = client.post("/auth/oauth/session")
    assert res.status_code == 200, res.text
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    assert client.get("/auth/me", headers=headers).json()["email"] == "g@example.com"
    assert client.post("/auth/oauth/session").status_code == 401


@pytest.mark.parametrize("existing, query, outcome", [
    (False, "error=access_denied", "failed"), (True, "code=c", "exists"),
])
def test_browser_callback_reports_failures_on_the_page(client, google, make_user, existing, query, outcome):
    if existing:
        make_user(email="g@example.com")
        google["email_verified"] = False
    res = client.get(f"/auth/google/callback?{query}", headers=BROWSER, follow_redirects=False)
    assert (res.status_code, res.headers["location"]) == (303, f"/?oauth={outcome}")
    assert "set-cookie" not in res.headers or "oauth_handoff" not in res.headers["set-cookie"]


def test_apple_browser_post_signs_in(client, apple):  # noqa: F811
    res = client.post("/auth/apple/callback", headers=BROWSER, follow_redirects=False,
                      data={"id_token": token(apple["nonce"]), "state": apple["state"]})
    assert (res.status_code, res.headers["location"]) == (303, "/?oauth=success")
    assert client.post("/auth/oauth/session").json()["user"]["email"] == "person@example.com"


def test_apple_cancel_returns_to_the_page(client, apple):  # noqa: F811
    res = client.post("/auth/apple/callback", headers=BROWSER, follow_redirects=False,
                      data={"error": "user_cancelled_authorize", "state": apple["state"]})
    assert (res.status_code, res.headers["location"]) == (303, "/?oauth=failed")


def test_buttons_exist_and_start_hidden():
    page = (ROOT / "static" / "index.html").read_text()
    for provider in ("google", "apple"):
        assert page.count(f'data-provider="{provider}" style="display: none;"') == 2
    assert page.count('class="oauth-section" style="display: none;"') == 2
    assert 'data-provider="facebook"' not in page


@needs_node
def test_only_configured_buttons_are_shown():
    out = html_written("script.js", """
        const make = provider => ({dataset: {provider}, style: {display: 'none'}});
        const buttons = [make('google'), make('apple')];
        const sections = [{style: {display: 'none'}}];
        document.querySelectorAll = s => s === '.btn-oauth' ? buttons : sections;
        showOAuthButtons(['apple']);
        document.getElementById('out').innerHTML =
            [...buttons, ...sections].map(e => e.style.display).join(',');""")
    assert out == "none,,"


@needs_node
def test_button_starts_the_flow_and_return_stores_tokens():
    out = html_written("script.js", """
        handleOAuth('google');
        const started = window.location.href;
        const stored = [];
        localStorage.setItem = (k, v) => stored.push(k + '=' + v);
        fetch = async url => ({ok: true, status: 200, json: async () => url === '/auth/oauth/session'
            ? {access_token: 'a', refresh_token: 'r'} : {email: 'g@example.com'}});
        showToast = () => {};
        completeOAuthLogin('success').then(() => {
            document.getElementById('out').innerHTML = [started, ...stored].join(' ');
        });""")
    assert out == "/auth/oauth/google kakuro-access-token=a kakuro-refresh-token=r"


def test_monthly_leaderboard_skips_accounts_without_username(client, db, make_user):
    from kakuro.models import ScoreRecord

    for user in (make_user(username=None), make_user(username="named")):
        db.add(ScoreRecord(user_id=user.id, puzzle_id=user.id, points=10, difficulty="easy"))
    db.commit()
    assert [e["username"] for e in client.get("/leaderboard/monthly").json()] == ["named"]


def test_account_without_username_can_choose_one_once(client, db, make_user, login):
    make_user(username="taken")
    headers, _ = login(make_user(username=None))

    def choose(name, **kwargs):
        return client.post("/auth/username", json={"username": name}, **kwargs)

    assert choose("solver").status_code == 401
    for bad in ("", "   ", "x" * 31, "a\nb"):
        assert choose(bad, headers=headers).status_code == 400, bad
    assert choose("taken", headers=headers).json()["detail"] == "Username already taken"
    assert choose("  solver ", headers=headers).json()["username"] == "solver"
    assert client.get("/auth/me", headers=headers).json()["username"] == "solver"
    assert choose("other", headers=headers).status_code == 409


@needs_node
@pytest.mark.parametrize("username, opened", [("null", "username"), ("'solver'", "")])
def test_page_asks_for_a_missing_username_after_sign_in(username, opened):
    out = html_written("script.js", """
        fetch = async url => ({ok: true, status: 200, json: async () => url === '/auth/oauth/session'
            ? {access_token: 'a', refresh_token: 'r'} : {email: 'g@example.com', username: %s}});
        showToast = () => {};
        const opened = [];
        openAuthModal = form => opened.push(form);
        completeOAuthLogin('success').then(() => {
            document.getElementById('out').innerHTML = opened.join(' ');
        });""" % username)
    assert out == opened
