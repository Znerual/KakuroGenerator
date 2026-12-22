import uuid

from kakuro.models import Puzzle, PuzzleInteraction


def payload(puzzle_id, **kw):
    data = {
        "id": puzzle_id, "width": 2, "height": 2, "difficulty": "easy",
        "grid": [[{"type": "BLOCK"}]], "userGrid": [[{"type": "BLOCK"}]], "status": "started",
        "rowNotes": [], "colNotes": [], "cellNotes": {}, "notebook": "", "rating": 0,
        "userComment": "",
    }
    data.update(kw)
    return data


def owned(client, make_user, login, **kw):
    owner = make_user()
    headers, _ = login(owner)
    pid = str(uuid.uuid4())
    res = client.post("/save", json=payload(pid, notebook="private", **kw), headers=headers)
    assert res.status_code == 200, res.text
    return owner, headers, pid


def row(db, pid):
    db.expire_all()
    return db.query(Puzzle).filter(Puzzle.id == pid).first()


def test_anonymous_cannot_overwrite_owned_puzzle(client, db, make_user, login):
    _, _, pid = owned(client, make_user, login)
    res = client.post("/save", json=payload(pid, notebook="evil", status="given_up"))
    assert res.status_code == 403
    assert (row(db, pid).notebook, row(db, pid).status) == ("private", "started")


def test_other_user_cannot_overwrite_owned_puzzle(client, db, make_user, login):
    _, _, pid = owned(client, make_user, login)
    other, _ = login(make_user())
    assert client.post("/save", json=payload(pid, notebook="evil"), headers=other).status_code == 403
    assert row(db, pid).notebook == "private"


def test_printed_puzzle_takes_feedback_once_from_non_owner(client, db, make_user, login):
    _, _, pid = owned(client, make_user, login)
    puzzle = row(db, pid)
    puzzle.short_id = "ABCD1234"
    db.commit()
    res = client.post("/save", json=payload(pid, notebook="evil", rating=4, userComment="nice"))
    assert res.status_code == 200
    assert (row(db, pid).rating, row(db, pid).user_comment, row(db, pid).notebook) == (4, "nice", "private")
    client.post("/save", json=payload(pid, rating=1, userComment="bad"))
    assert (row(db, pid).rating, row(db, pid).user_comment) == (4, "nice")


def test_anonymous_puzzle_stays_writable(client, db):
    pid = str(uuid.uuid4())
    assert client.post("/save", json=payload(pid)).status_code == 200
    assert client.post("/save", json=payload(pid, userComment="more")).status_code == 200
    assert row(db, pid).user_comment == "more"


def test_invalid_token_is_not_treated_as_anonymous_on_save(client):
    res = client.post("/save", json=payload(str(uuid.uuid4())), headers={"Authorization": "Bearer expired"})
    assert res.status_code == 401


def test_load_hides_private_fields_from_others(client, make_user, login):
    _, headers, pid = owned(client, make_user, login, rating=5)
    mine = client.get(f"/load/{pid}", headers=headers).json()
    assert mine["notebook"] == "private"
    theirs = client.get(f"/load/{pid}").json()
    assert theirs["grid"] == mine["grid"]
    assert (theirs["notebook"], theirs["userGrid"], theirs["rating"]) == ("", None, 0)


def test_anonymous_list_does_not_expose_other_puzzles(client):
    client.post("/save", json=payload(str(uuid.uuid4())))
    assert client.get("/list_saved").json() == []


def test_anonymous_cannot_delete(client, db):
    pid = str(uuid.uuid4())
    client.post("/save", json=payload(pid))
    assert client.delete(f"/delete/{pid}").status_code in (401, 403)
    assert client.get(f"/load/{pid}").status_code == 200


def test_user_cannot_delete_others_puzzle(client, db, make_user, login):
    _, headers, pid = owned(client, make_user, login)
    other, _ = login(make_user())
    assert client.delete(f"/delete/{pid}", headers=other).status_code == 404
    assert row(db, pid) is not None
    assert client.delete(f"/delete/{pid}", headers=headers).status_code == 200


def test_others_cannot_log_interactions_on_owned_puzzle(client, db, make_user, login):
    _, _, pid = owned(client, make_user, login)
    entry = {"puzzle_id": pid, "action_type": "INPUT", "client_timestamp": "2026-01-01T00:00:00"}
    client.post("/log/interaction", json=entry)
    client.post("/log/batch_interaction", json=[entry])
    other, _ = login(make_user())
    client.post("/log/interaction", json=entry, headers=other)
    assert db.query(PuzzleInteraction).count() == 0


def test_book_size_is_bounded(client, make_user, login):
    headers, _ = login(make_user())
    res = client.post("/api/generate-book", json={"num_puzzles": 100000}, headers=headers)
    assert res.status_code == 422


def test_expired_token_is_not_served_the_anonymous_view(client, make_user, login):
    _, _, pid = owned(client, make_user, login)
    stale = {"Authorization": "Bearer expired"}
    # A stripped copy would be saved back over the owner's progress after a token refresh.
    assert client.get(f"/load/{pid}", headers=stale).status_code == 401
    assert client.get("/list_saved", headers=stale).status_code == 401
