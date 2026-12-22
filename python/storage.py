from typing import List, Dict, Optional
import os
import re
import json
import uuid
import sys
import logging

logger = logging.getLogger(__name__)


def get_storage_path():
    if getattr(sys, 'frozen', False):
        # We are running in a bundle, use the directory of the executable
        base_dir = os.path.dirname(sys.executable)
    else:
        # Normal Python environment
        base_dir = os.path.dirname(os.path.abspath(__file__))
    
    storage_dir = os.path.join(base_dir, "saved_puzzles")
    return storage_dir

STORAGE_DIR = get_storage_path()

# Puzzle ids come from the client and become file names.
SAFE_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


def _puzzle_path(puzzle_id: str) -> Optional[str]:
    """Path of a puzzle file, or None if the id is not safe to use as a file name."""
    if not re.fullmatch(SAFE_ID_PATTERN, puzzle_id):
        return None
    return os.path.join(STORAGE_DIR, f"{puzzle_id}.json")


def ensure_storage_dir():
    if not os.path.exists(STORAGE_DIR):
        os.makedirs(STORAGE_DIR)

def save_puzzle(puzzle_id: str, data: Dict):
    filepath = _puzzle_path(puzzle_id)
    if filepath is None:
        raise ValueError("Unsafe puzzle id")
    ensure_storage_dir()
    with open(filepath, "w") as f:
        json.dump(data, f, indent=4)

def load_puzzle(puzzle_id: str) -> Optional[Dict]:
    filepath = _puzzle_path(puzzle_id)
    if filepath is None or not os.path.exists(filepath):
        return None
    with open(filepath, "r") as f:
        return json.load(f)

def list_puzzles() -> List[Dict]:
    ensure_storage_dir()
    puzzles = []
    for filename in os.listdir(STORAGE_DIR):
        if filename.endswith(".json"):
            filepath = os.path.join(STORAGE_DIR, filename)
            try:
                with open(filepath, "r") as f:
                    data = json.load(f)
                    # Return metadata
                    puzzles.append({
                        "id": data.get("id"),
                        "difficulty": data.get("difficulty"),
                        "width": data.get("width"),
                        "height": data.get("height"),
                        "grid": data.get("grid"),
                        "userGrid": data.get("userGrid"),
                        "status": data.get("status", "started"),
                        "timestamp": data.get("timestamp")
                    })
            except Exception as e:
                logger.error(f"Error reading {filename}: {e}")
    return puzzles

def delete_puzzle(puzzle_id: str) -> bool:
    filepath = _puzzle_path(puzzle_id)
    if filepath is not None and os.path.exists(filepath):
        os.remove(filepath)
        return True
    return False
