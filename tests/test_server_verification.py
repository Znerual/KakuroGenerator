"""The server, not the client, decides a puzzle's difficulty and whether it is solved."""

import copy
import datetime
import uuid

import pytest
from sqlalchemy import text

from kakuro.models import Puzzle, PuzzleInteraction, PuzzleTemplate, ScoreRecord
from tests.test_security_ownership import payload


def block(clue_h=None, clue_v=None):
    cell = {"type": "BLOCK"}
    # The C++ generator stores numbers as strings and omits missing clues.
    if clue_h:
        cell["clue_h"] = str(clue_h)
    if clue_v:
        cell["clue_v"] = str(clue_v)
    return cell


def white(value):
    return {"type": "WHITE", "value": str(value)}


GRID = [
    [block(), block(clue_v=4), block(clue_v=6)],
    [block(clue_h=3), white(1), white(2)],
    [block(clue_h=7), white(3), white(4)],
]


def filled(values=(1, 2, 3, 4), grid=GRID):
    result = copy.deepcopy(grid)
    cells = [c for row in result for c in row if c["type"] == "WHITE"]
    for cell, value in zip(cells, values):
        cell["userValue"] = value
    return result


def add_template(db, difficulty="easy", server=True):
    template = PuzzleTemplate(
        width=3, height=3, difficulty=difficulty, grid=GRID,
        difficulty_score=12.0 if server else 0.0,
        difficulty_data={"rating": "Easy"} if server else {},
    )
    db.add(template)
    db.commit()
    return template


def body(template_id, puzzle_id=None, **kw):
    kw.setdefault("userGrid", filled())
    kw.setdefault("status", "solved")
    return payload(puzzle_id or str(uuid.uuid4()), template_id=template_id, grid=GRID, width=3, height=3, **kw)


@pytest.fixture
def player(make_user, login):
    user = make_user()
    headers, _ = login(user)
    return user, headers


def save(client, data, headers=None):
    res = client.post("/save", json=data, headers=headers or {})
    assert res.status_code == 200, res.text


def stats(db, user):
    db.expire_all()
    db.refresh(user)
    return user.kakuros_solved, user.total_score


def row(db, puzzle_id):
    db.expire_all()
    return db.query(Puzzle).filter(Puzzle.id == puzzle_id).one()


def test_difficulty_comes_from_the_stored_template(client, db, player):
    user, headers = player
    data = body(add_template(db).id, difficulty="hard")
    save(client, data, headers)
    assert stats(db, user) == (1, 25)
    assert row(db, data["id"]).difficulty == "easy"
    assert db.query(ScoreRecord).one().difficulty == "easy"


@pytest.mark.parametrize("user_grid", [
    None,
    GRID,
    filled((1, 2, 3, 5)),
    filled((2, 1, 2, 5)),
    [[{"type": "BLOCK"}]],
    filled(("x", 2, 3, 4)),
], ids=["none", "empty", "wrong-sum", "wrong-columns", "wrong-shape", "not-a-number"])
def test_solved_claim_without_a_solution_is_rejected(client, db, player, user_grid):
    user, headers = player
    data = body(add_template(db).id, userGrid=user_grid)
    save(client, data, headers)
    assert stats(db, user) == (0, 0)
    assert row(db, data["id"]).status == "started"


def test_clients_grid_does_not_replace_the_templates(client, db, player):
    user, headers = player
    data = body(add_template(db, "hard").id)
    data["grid"] = [[block(), block(clue_v=1)], [block(clue_h=1), white(1)]]
    data["userGrid"] = filled((1,), data["grid"])
    save(client, data, headers)
    assert stats(db, user) == (0, 0)


@pytest.mark.parametrize("template_id", [None, "no-such-template"])
def test_unknown_puzzle_is_saved_but_not_scored(client, db, player, template_id):
    user, headers = player
    data = body(template_id, difficulty="hard")
    save(client, data, headers)
    save(client, data, headers)
    assert stats(db, user) == (0, 0)
    assert db.query(ScoreRecord).count() == 0
    assert row(db, data["id"]).user_grid == filled()


def test_client_published_template_is_neither_scored_nor_served(client, db, player):
    user, headers = player
    save(client, body(None, difficulty="hard"), headers)
    published = db.query(PuzzleTemplate).one()
    other = body(published.id, difficulty="hard")
    save(client, other, headers)
    assert stats(db, user) == (0, 0)
    server = add_template(db, "hard")
    feed = client.get("/feed?difficulty=hard&limit=1").json()
    assert [p["template_id"] for p in feed] == [server.id]


def test_template_scores_once_per_user_even_after_deletion(client, db, player):
    user, headers = player
    template = add_template(db)
    first = body(template.id)
    save(client, first, headers)
    save(client, body(template.id), headers)
    assert stats(db, user) == (1, 25)
    assert client.delete(f"/delete/{first['id']}", headers=headers).status_code == 200
    save(client, body(template.id), headers)
    assert stats(db, user) == (1, 25)


def test_puzzle_from_the_feed_can_be_solved(client, db, player):
    user, headers = player
    add_template(db)
    puzzle = client.get("/feed?difficulty=easy&limit=1", headers=headers).json()[0]
    started = body(puzzle["template_id"], puzzle["id"], status="started", userGrid=puzzle["grid"])
    save(client, started, headers)
    save(client, body(puzzle["template_id"], puzzle["id"]), headers)
    assert stats(db, user) == (1, 25)
    assert row(db, puzzle["id"]).status == "solved"


def test_printed_puzzle_of_the_owner_scores(client, db, player):
    user, headers = player
    add_template(db)
    res = client.post("/api/generate-book", json={"difficulty": "easy", "num_puzzles": 1}, headers=headers)
    assert res.status_code == 200, res.text
    book = db.query(Puzzle).one()
    save(client, body(book.template_id, book.id), headers)
    assert stats(db, user) == (1, 25)


def test_anonymous_solved_state_is_checked(client, db):
    template = add_template(db)
    wrong = body(template.id, userGrid=filled((9, 9, 9, 9)))
    right = body(template.id)
    for data in (wrong, wrong, right):
        save(client, data)
    assert row(db, wrong["id"]).status == "started"
    assert row(db, right["id"]).status == "solved"


def test_anonymous_puzzle_continued_after_login(client, db, player):
    user, headers = player
    data = body(add_template(db).id, status="started", userGrid=GRID)
    save(client, data)
    save(client, {**data, "status": "solved", "userGrid": filled()}, headers)
    assert stats(db, user) == (1, 25)


def test_puzzle_saved_as_solved_before_stays_solved(client, db, player):
    user, headers = player
    pid = str(uuid.uuid4())
    db.add(Puzzle(id=pid, user_id=user.id, width=3, height=3, difficulty="hard", grid=GRID, status="solved"))
    db.commit()
    save(client, body(None, pid, userGrid=GRID), headers)
    assert row(db, pid).status == "solved"
    assert stats(db, user) == (0, 0)


def test_startup_adds_and_fills_score_template_column(app_env, db, player, monkeypatch):
    user, _ = player
    template = add_template(db)
    db.add(Puzzle(id="p1", user_id=user.id, template_id=template.id, width=3, height=3,
                  difficulty="easy", grid=GRID))
    db.commit()
    db.execute(text("DROP TABLE score_records"))
    db.execute(text("CREATE TABLE score_records (id INTEGER PRIMARY KEY, user_id TEXT, puzzle_id TEXT, "
                    "points INTEGER, difficulty TEXT, created_at DATETIME)"))
    db.execute(text("INSERT INTO score_records (user_id, puzzle_id, points, difficulty) "
                    "VALUES (:u, 'p1', 25, 'easy')"), {"u": user.id})
    db.commit()
    monkeypatch.setattr(app_env.generator_service, "start", lambda ranges: None)
    monkeypatch.setattr(app_env, "system_monitor_task", lambda: None)
    app_env.startup_event()
    assert db.query(ScoreRecord).one().template_id == template.id


def test_generated_puzzles_pass_the_rules_check(app_env):
    from kakuro.kakuro_wrapper import generate_kakuro
    from kakuro.verification import solves_puzzle

    for size, difficulty in [(6, "very_easy"), (8, "easy"), (10, "medium")] * 2:
        grid = generate_kakuro(size, size, difficulty).to_dict()
        answer = copy.deepcopy(grid)
        for cells in answer:
            for cell in cells:
                if cell["type"] == "WHITE":
                    cell["userValue"] = int(cell["value"])
        assert solves_puzzle(grid, answer)


def test_admin_solve_statistics_skip_unknown_puzzles(client, db, make_user, login):
    headers, _ = login(make_user(is_admin=True))
    known = add_template(db, "easy")
    # The second row is what a forged save from before the fix left behind.
    for pid, template_id, claimed in [("known", known.id, "hard"), ("forged", None, "hard")]:
        db.add(Puzzle(id=pid, template_id=template_id, width=3, height=3, difficulty=claimed,
                      grid=GRID, status="solved"))
        for second in (1, 9):
            db.add(PuzzleInteraction(puzzle_id=pid, action_type="INPUT", duration_ms=1000,
                                     timestamp=datetime.datetime(2026, 1, 1, 0, 0, second)))
    db.commit()
    res = client.get("/admin/stats/solving", headers=headers)
    assert res.status_code == 200, res.text
    assert [(s["difficulty"], s["puzzle_count"]) for s in res.json()["avg_solve_times"]] == [("easy", 1)]
    assert [(m["difficulty"], m["samples"]) for m in res.json()["avg_move_speeds"]] == [("easy", 2)]
