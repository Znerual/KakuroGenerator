"""
Server-side judgement of puzzles. Difficulty and solved state sent by a client are
only claims; scores and statistics rely on what is decided here.
"""

from typing import List, Optional

from sqlalchemy import String, cast

from .models import PuzzleTemplate

# Templates published from a client's save carry no difficulty data, so their grid
# and difficulty are not trustworthy. Only the generator fills it in.
SERVER_GENERATED = cast(PuzzleTemplate.difficulty_data, String) != "{}"


def is_server_generated(template: Optional[PuzzleTemplate]) -> bool:
    return template is not None and bool(template.difficulty_data)


def solves_puzzle(grid: List[List[dict]], user_grid: Optional[List[List[dict]]]) -> bool:
    """
    True if the digits in user_grid satisfy the Kakuro rules for grid: every white
    cell holds 1-9 and every run adds up to its clue without repeating a digit.
    Any solution counts, not only the one the puzzle was generated from.
    """
    try:
        if len(grid) != len(user_grid) or any(len(a) != len(b) for a, b in zip(grid, user_grid)):
            return False
        digits = {}
        for r, row in enumerate(grid):
            for c, cell in enumerate(row):
                if cell["type"] == "WHITE":
                    entry = str(user_grid[r][c].get("userValue"))
                    if len(entry) != 1 or entry not in "123456789":
                        return False
                    digits[r, c] = int(entry)
        if not digits:
            return False
        for (r, c) in digits:
            for dr, dc, clue_name in ((0, 1, "clue_h"), (1, 0, "clue_v")):
                if (r - dr, c - dc) in digits:
                    continue  # not the start of a run
                if r - dr < 0 or c - dc < 0:
                    return False
                run = []
                y, x = r, c
                while (y, x) in digits:
                    run.append(digits[y, x])
                    y, x = y + dr, x + dc
                if len(set(run)) != len(run) or sum(run) != int(grid[r - dr][c - dc][clue_name]):
                    return False
        return True
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False
