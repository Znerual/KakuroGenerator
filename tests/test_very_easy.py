from python.kakuro import KakuroBoard, CellType
from python.solver import CSPSolver
import random
import statistics

def test_very_easy():
    print("Testing 'Very Easy' generation...")
    random.seed(1)
    width, height = 8, 8
    # The pure-Python generator succeeds on only about one attempt in four
    for _ in range(40):
        board = KakuroBoard(width, height)
        solver = CSPSolver(board)
        if solver.generate_puzzle("very_easy"):
            break
    else:
        raise AssertionError("no puzzle generated in 40 attempts")
    
    # Check sector lengths
    all_sectors = board.sectors_h + board.sectors_v
    max_len = max(len(s) for s in all_sectors)
    print(f"Max sector length: {max_len}")
    assert max_len <= 5, f"Sector length {max_len} exceeds 5"
    
    # Check if numbers are generally small
    values = [cell.value for cell in board.white_cells if cell.value is not None]
    avg_val = statistics.mean(values)
    print(f"Average value: {avg_val:.2f}")
    print(f"Values: {sorted(values)}")
    
    # Check clues
    clues = []
    for r in range(height):
        for c in range(width):
            cell = board.grid[r][c]
            if cell.type == CellType.BLOCK:
                if cell.clue_h: clues.append(cell.clue_h)
                if cell.clue_v: clues.append(cell.clue_v)
    
    avg_clue = statistics.mean(clues)
    print(f"Average clue: {avg_clue:.2f}")
    print(f"Clues: {sorted(clues)}")

if __name__ == "__main__":
    test_very_easy()
