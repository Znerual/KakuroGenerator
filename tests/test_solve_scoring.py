import uuid

from kakuro.models import PuzzleTemplate, ScoreRecord
from tests.test_security_ownership import payload
from tests.test_server_verification import add_template, body


def test_first_solve_of_logged_in_user_counts_once(client, db, make_user, login):
    user = make_user()
    headers, _ = login(user)
    template_id = add_template(db).id
    pid = str(uuid.uuid4())
    for status in ("solved", "started", "solved"):
        res = client.post("/save", json=body(template_id, pid, status=status), headers=headers)
        assert res.status_code == 200, res.text
    db.refresh(user)
    assert (user.kakuros_solved, user.total_score) == (1, 25)
    assert db.query(ScoreRecord).count() == 1


def test_progress_save_without_template_publishes_one(client, db, make_user, login):
    headers, _ = login(make_user())
    res = client.post("/save", json=payload(str(uuid.uuid4()), status="given_up"), headers=headers)
    assert res.status_code == 200, res.text
    assert db.query(PuzzleTemplate).count() == 1
