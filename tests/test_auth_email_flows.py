from datetime import datetime, timedelta, timezone

import pytest


def resend(client, email):
    return client.post("/auth/resend-verification", json={"email": email})


def test_resend_issues_a_new_code_and_resets_attempts(client, db, make_user):
    user = make_user(email_verified=False, verification_code="111111", verification_attempts=5,
                     verification_code_expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    res = resend(client, user.email)
    assert res.status_code == 200, res.text
    db.refresh(user)
    assert user.verification_code != "111111" and user.verification_attempts == 0


def test_resend_waits_between_codes(client, make_user):
    user = make_user(email_verified=False)
    assert resend(client, user.email).status_code == 200
    res = resend(client, user.email)
    assert res.status_code == 429
    assert "60 seconds" in res.json()["detail"]


def test_resend_is_capped_per_day(client, db, make_user):
    user = make_user(email_verified=False)
    for _ in range(10):
        assert resend(client, user.email).status_code == 200
        db.refresh(user)  # otherwise the stale None is not written back
        user.verification_code_expires_at = None
        db.commit()
    assert resend(client, user.email).status_code == 429


@pytest.mark.parametrize("email", ["nobody@example.com"])
def test_resend_for_unknown_email(client, email):
    assert resend(client, email).status_code == 200


def test_resend_rate_limit_per_ip(client, monkeypatch):
    from kakuro.routes.auth_routes import limiter

    monkeypatch.setattr(limiter, "enabled", True)
    limiter.reset()
    codes = [resend(client, "nobody@example.com").status_code for _ in range(6)]
    limiter.reset()
    assert codes == [200] * 5 + [429]


def test_reset_password_with_bad_token(client):
    res = client.post("/auth/reset-password", json={"token": "bad", "new_password": "whatever1"})
    assert res.status_code == 400


def test_secrets_stay_out_of_logs(client, make_user, capsys, caplog):
    user = make_user()
    client.post("/auth/forgot-password", json={"email": user.email})
    client.get("/reset-password?token=sekret-token", follow_redirects=False)
    assert "reset-password?token=" not in capsys.readouterr().out
    assert not [r for r in caplog.records if r.name == "kakuro_main" and "sekret-token" in r.getMessage()]
