"""User-controlled strings must not reach innerHTML as markup."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EVIL = """x<img src=x onerror=alert(1)>'"q"""

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def html_written(script, snippet):
    code = f"const E = {json.dumps(EVIL)};\n{snippet}"
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "frontend_harness.js"), str(ROOT / "static" / script), code],
        capture_output=True, text=True, timeout=30,
    )
    assert out.returncode == 0, out.stderr
    written = json.loads(out.stdout)
    assert written, "nothing was rendered"
    return "".join(written)


def assert_inert(html):
    assert "<img src=x" not in html
    assert "alert(1)>'" not in html


def test_leaderboard():
    assert_inert(html_written("script.js", """
        state.leaderboardData = [{username: E, avatar: E, score: 1, solved: 1}];
        renderLeaderboard();"""))


def test_puzzle_library():
    html = html_written("script.js", """
        setupGlobals();
        libraryList = document.getElementById('library-list');
        fetch = async () => ({status: 200, json: async () => [{id: E, difficulty: 'easy', width: E, height: 1,
            status: 'started', timestamp: 0, userGrid: [[{type: 'WHITE', userValue: E}]]}]});
        renderLibrary();""")
    assert_inert(html)
    assert "onclick" not in html


def test_block_cell_clues():
    assert_inert(html_written("script.js", "createGridCell({type: 'BLOCK', clue_h: E, clue_v: E}, 0, 0);"))


@pytest.mark.parametrize("snippet", [
    "updatePerformanceView({requests: [{path: E, auth_status: E, avg_ms: 1, count: 1}]});",
    "updatePuzzlesTable([{id: E, user: E, difficulty: E, rating: 1, comment: E, date: 0}]);",
    "updateAuthLogsTable([{email: E, action: E, status: E, ip_address: E, timestamp: 0}]);",
    """adminFetch = async () => ({puzzle: {id: E, user: E, difficulty: E, status: E, rating: 1,
        difficulty_vote: E, comment: E, date: 0}, interactions: [{action: E, new: E, duration: 1,
        timestamp: 0}]}); inspectPuzzle('1');""",
    """document.getElementById('journey-search').value = 'u';
        adminFetch = async () => ({user: {id: E, email: E, username: E, kakuros_solved: E, last_login: 0},
        interactions: [{action_type: E, puzzle_id: E, details: E, timestamp: 0}]}); loadUserJourney();""",
], ids=["performance", "puzzles", "auth-logs", "inspector", "journey"])
def test_admin_views(snippet):
    html = html_written("admin.js", snippet)
    assert_inert(html)
    assert "inspectPuzzle('" not in html


def test_tokens_are_not_taken_from_the_url():
    assert "get('access_token')" not in (ROOT / "static" / "script.js").read_text()
