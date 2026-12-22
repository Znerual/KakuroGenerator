import uuid

import pytest

from kakuro.models import PuzzleTemplate, ScoreRecord
from tests.test_security_ownership import payload


@pytest.mark.parametrize("template_id", [None, "some-template"])
def test_first_solve_of_logged_in_user_counts_once(client, db, make_user, login, template_id):
    user = make_user()
    headers, _ = login(user)
    pid = str(uuid.uuid4())
    for status in ("solved", "started", "solved"):
        res = client.post("/save", json=payload(pid, status=status, template_id=template_id), headers=headers)
        assert res.status_code == 200, res.text
    db.refresh(user)
    assert (user.kakuros_solved, user.total_score) == (1, 25)
    assert db.query(ScoreRecord).count() == 1


def test_progress_save_without_template_publishes_one(client, db, make_user, login):
    headers, _ = login(make_user())
    res = client.post("/save", json=payload(str(uuid.uuid4()), status="given_up"), headers=headers)
    assert res.status_code == 200, res.text
    assert db.query(PuzzleTemplate).count() == 1
