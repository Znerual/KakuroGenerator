import pytest

from tests.test_security_ownership import payload

UNSAFE = ["../escape", "..", "a/b", "a\\b", "/tmp/abs", "", "x" * 65, "a\x00b", "a.json"]


@pytest.mark.parametrize("bad", UNSAFE)
def test_storage_refuses_unsafe_ids(tmp_path, monkeypatch, bad):
    import kakuro.storage as storage

    monkeypatch.setattr(storage, "STORAGE_DIR", str(tmp_path / "store"))
    (tmp_path / "escape.json").write_text('{"id": "outside"}')
    with pytest.raises(ValueError):
        storage.save_puzzle(bad, {})
    assert storage.load_puzzle(bad) is None
    assert storage.delete_puzzle(bad) is False
    assert (tmp_path / "escape.json").read_text() == '{"id": "outside"}'


@pytest.mark.parametrize("bad", ["../../escape", "/tmp/kakuro-abs", "a'b<c>"])
def test_save_endpoint_rejects_unsafe_ids(client, db, tmp_path, bad):
    from kakuro.models import Puzzle

    assert client.post("/save", json=payload(bad)).status_code == 422
    assert db.query(Puzzle).count() == 0
    assert not (tmp_path / "escape.json").exists()


def test_safe_ids_round_trip(tmp_path, monkeypatch):
    import kakuro.storage as storage

    monkeypatch.setattr(storage, "STORAGE_DIR", str(tmp_path))
    for good in ["98ee10b5-2ce3-4c29-92fd-b0fba596ae1b", "ABCD1234", "my_puzzle"]:
        storage.save_puzzle(good, {"id": good})
        assert storage.load_puzzle(good) == {"id": good}
        assert storage.delete_puzzle(good)
