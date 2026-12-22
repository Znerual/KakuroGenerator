from kakuro.auth import create_access_token, create_refresh_token, create_password_reset_token


def refresh(client, token):
    return client.post("/auth/refresh", json={"refresh_token": token})


def test_refresh_works_while_logged_in(client, make_user, login):
    _, tokens = login(make_user())
    assert refresh(client, tokens["refresh_token"]).status_code == 200


def test_logout_revokes_refresh_and_access_tokens(client, make_user, login):
    headers, tokens = login(make_user())
    assert client.post("/auth/logout", headers=headers).status_code == 200
    assert refresh(client, tokens["refresh_token"]).status_code == 401
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get("/auth/check", headers=headers).json() == {"authenticated": False}


def test_logout_works_with_an_expired_access_token(client, db, make_user, login):
    from datetime import timedelta
    from jose import jwt
    import kakuro.config as config

    user = make_user()
    _, tokens = login(user)
    sid = jwt.get_unverified_claims(tokens["access_token"])["sid"]
    expired = create_access_token(user.id, sid, expires_delta=timedelta(minutes=-1))
    client.post("/auth/logout", headers={"Authorization": f"Bearer {expired}"})
    assert refresh(client, tokens["refresh_token"]).status_code == 401
    assert jwt.decode(tokens["refresh_token"], config.JWT_SECRET_KEY, algorithms=["HS256"])["sid"] == sid


def test_token_without_session_is_refused(client, make_user):
    user = make_user()
    assert refresh(client, create_refresh_token(user.id)).status_code == 401
    res = client.get("/auth/me", headers={"Authorization": f"Bearer {create_access_token(user.id)}"})
    assert res.status_code == 401


def test_refresh_token_is_not_an_access_token(client, make_user, login):
    _, tokens = login(make_user())
    res = client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['refresh_token']}"})
    assert res.status_code == 401


def test_password_reset_token_is_single_use_and_ends_sessions(client, make_user, login):
    user = make_user()
    _, tokens = login(user)
    token = create_password_reset_token(user.id, user.email, user.password_hash)
    res = client.post("/auth/reset-password", json={"token": token, "new_password": "newpassword1"})
    assert res.status_code == 200, res.text
    assert refresh(client, tokens["refresh_token"]).status_code == 401
    res = client.post("/auth/reset-password", json={"token": token, "new_password": "attacker123"})
    assert res.status_code == 400
