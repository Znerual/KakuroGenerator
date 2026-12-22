"""Shared fixtures: a temporary SQLite database and storage folder, no network, no server."""

import os
import sys
import tempfile
import uuid

_TMP = tempfile.mkdtemp(prefix="kakuro-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}/test.db"
os.environ["JWT_SECRET_KEY"] = "test-only-secret-0123456789abcdef0123456789"
os.environ["DEBUG"] = "false"
# Empty values take precedence over a local .env file, so no mail is ever sent.
os.environ["RESEND_API_KEY"] = ""

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    import main
    import kakuro.storage as storage
    from kakuro.database import Base, engine, init_db
    from kakuro.routes.auth_routes import limiter

    Base.metadata.drop_all(bind=engine)
    init_db()
    monkeypatch.setattr(storage, "STORAGE_DIR", str(tmp_path / "saved_puzzles"))
    monkeypatch.setattr(limiter, "enabled", False)
    return main


@pytest.fixture
def client(app_env):
    # Not used as a context manager: the startup hook would start the background generator.
    return TestClient(app_env.app, base_url="https://testserver")


@pytest.fixture
def db(app_env):
    from kakuro.database import SessionLocal

    with SessionLocal() as session:
        yield session


@pytest.fixture
def make_user(db):
    from kakuro.auth import hash_password
    from kakuro.models import User

    def _make(email=None, password="password123", **kwargs):
        name = uuid.uuid4().hex[:10]
        kwargs.setdefault("email_verified", True)
        kwargs.setdefault("username", name)
        user = User(email=email or f"{name}@example.com", password_hash=hash_password(password), **kwargs)
        db.add(user)
        db.commit()
        return user

    return _make


@pytest.fixture
def login(client):
    def _login(user, password="password123"):
        res = client.post("/auth/login", json={"email": user.email, "password": password})
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['access_token']}"}, res.json()

    return _login
