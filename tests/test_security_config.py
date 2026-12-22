import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run(code, tmp_path, **env):
    base = {k: v for k, v in os.environ.items() if k not in ("JWT_SECRET_KEY", "DEBUG", "APP_HOST")}
    # An empty value keeps a developer's .env file from leaking into the test.
    base.update({"JWT_SECRET_KEY": "", "DATABASE_URL": f"sqlite:///{tmp_path}/c.db", "PYTHONPATH": str(ROOT)})
    base.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=base,
                          capture_output=True, text=True, timeout=60)


def test_production_refuses_to_start_without_secret(tmp_path):
    res = run("import kakuro.config", tmp_path, APP_HOST="https://kakuro.example.com")
    assert res.returncode != 0
    assert "JWT_SECRET_KEY" in res.stderr


@pytest.mark.parametrize("env", [{"DEBUG": "true"}, {"APP_HOST": "http://localhost:8000"}])
def test_local_development_needs_no_secret(tmp_path, env):
    res = run("import kakuro.config as a, python.config as b; print(a.JWT_SECRET_KEY == b.JWT_SECRET_KEY, len(a.JWT_SECRET_KEY) >= 32)",
              tmp_path, **env)
    assert res.stdout.split() == ["True", "True"], res.stderr


def test_app_loads_each_module_once(tmp_path):
    code = ("import sys\nimport main\n"
            "print(sorted(m for m in sys.modules if m == 'python' or m.startswith('python.')))")
    res = run(code, tmp_path, DEBUG="true")
    assert res.stdout.strip().splitlines()[-1] == "[]", res.stderr
