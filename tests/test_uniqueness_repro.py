
import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from python.kakuro import KakuroBoard, CellType
from python.solver import CSPSolver
import random

def test_repro():
    print("Testing for non-unique puzzles...")
    random.seed(1)
    generated = 0
    
    for i in range(40):
        if generated == 3:
            break
        board = KakuroBoard(8, 8)
        solver = CSPSolver(board)
        if not solver.generate_puzzle("very_easy"):
            continue
        generated += 1
        is_unique, _ = solver.check_uniqueness()
        assert is_unique, f"Puzzle {i+1} is not unique"

    assert generated > 0

if __name__ == "__main__":
    test_repro()
