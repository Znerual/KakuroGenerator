from datetime import datetime, timedelta, timezone


def pending(make_user, code="123456"):
    return make_user(
        email_verified=False,
        verification_code=code,
        verification_code_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


def verify(client, email, code):
    return client.post("/auth/verify-email", json={"email": email, "code": code})


def test_verified_user_gets_no_tokens(client, make_user):
    user = make_user()
    res = verify(client, user.email, "000000")
    assert res.status_code == 400
    assert "access_token" not in res.json()


def test_unknown_email_is_indistinguishable_from_wrong_code(client, make_user):
    user = pending(make_user)
    wrong = verify(client, user.email, "000000")
    unknown = verify(client, "nobody@example.com", "000000")
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())


def test_correct_code_logs_in_once(client, make_user):
    user = pending(make_user)
    assert "access_token" in verify(client, user.email, "123456").json()
    assert verify(client, user.email, "123456").status_code == 400


def test_code_is_locked_after_five_wrong_attempts(client, make_user):
    user = pending(make_user)
    for _ in range(5):
        assert verify(client, user.email, "000000").status_code == 400
    res = verify(client, user.email, "123456")
    assert res.status_code == 429
    assert "access_token" not in res.json()


def test_non_ascii_code_is_rejected(client, make_user):
    user = pending(make_user)
    assert verify(client, user.email, "１２３４５６").status_code == 400


def test_startup_adds_attempt_column_to_existing_database(app_env, monkeypatch):
    from sqlalchemy import inspect, text
    from kakuro.database import engine

    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP COLUMN verification_attempts"))
    monkeypatch.setattr(app_env.generator_service, "start", lambda *a: None)
    monkeypatch.setattr(app_env, "system_monitor_task", lambda: None)
    app_env.startup_event()
    assert "verification_attempts" in [c["name"] for c in inspect(engine).get_columns("users")]
