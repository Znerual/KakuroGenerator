from fastapi import FastAPI, HTTPException, Depends, Request 
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import func, select, update, desc, case, cast, Float, or_
import os
import sys
import webbrowser
import threading
import time
from kakuro import KakuroBoard, CSPSolver
import uvicorn
import uuid
import datetime
import traceback
import logging
from pydantic import BaseModel, Field
from typing import List, Optional, Dict
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

class BookSettings(BaseModel):
    difficulty: str = "medium"
    num_puzzles: int = Field(4, ge=1, le=5)
    puzzles_per_page: int = Field(1, ge=1, le=2)

# Import auth and database modules
import kakuro.storage as storage
from kakuro.database import init_db, get_db
from kakuro.models import User, Puzzle, PuzzleTemplate, generate_short_id, ScoreRecord
from kakuro.auth import get_current_user, get_required_user, get_current_user_and_session
from kakuro.analytics import log_interaction
from kakuro.routes.auth_routes import router as auth_router, limiter
from kakuro.routes.admin_routes import router as admin_router
from kakuro.generator_service import generator_service
from kakuro.verification import SERVER_GENERATED, is_server_generated, solves_puzzle
import kakuro.config as config
from kakuro.performance import Timer, log_system_performance, record_metric
import kakuro.performance as performance
import kakuro.generate_book as book_gen
import io

# Configure logging
root_logger = logging.getLogger()
root_logger.setLevel(logging.DEBUG)

# Clear existing handlers to avoid duplicates during reload
if root_logger.hasHandlers():
    root_logger.handlers.clear()

file_handler = logging.FileHandler("kakuro_debug.log", mode='a')
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
root_logger.addHandler(file_handler)

stream_handler = logging.StreamHandler()
stream_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
root_logger.addHandler(stream_handler)

logger = logging.getLogger("kakuro_main")
logger.info("Logging initialized or re-initialized")

app = FastAPI(title="Kakuro Generator", version="1.0.0")

# Session middleware for OAuth (required by Authlib)
app.add_middleware(SessionMiddleware, secret_key=config.JWT_SECRET_KEY)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://kakuro.servegame.com",
        "https://www.kakuro.servegame.com",
    ] if not config.DEBUG else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response

# Trust proxy headers (e.g., X-Forwarded-Proto) from local proxy
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=["127.0.0.1", "::1"])

# Include authentication routes
app.include_router(auth_router)
# Include admin routes
app.include_router(admin_router)

@app.middleware("http")
async def performance_middleware(request: Request, call_next):
    """
    Middleware to track request duration and active request count.
    """
    import time
    from kakuro.database import SessionLocal
    from kakuro.auth import decode_token # Assuming you have this helper
    from kakuro.models import User

    # 1. Skip tracking for static files (prevents DB bloat and saves performance)
    if request.url.path.startswith("/static") or request.url.path == "/favicon.ico":
        return await call_next(request)

    
    # Increment active requests
    performance.ACTIVE_REQUESTS += 1
    start_time = time.perf_counter()
    
    try:
        response = await call_next(request)
        duration = (time.perf_counter() - start_time) * 1000 # ms
        
        # Log metric (we do this in a background-ish way or just quickly)
        # To avoid blocking the response, we could use BackgroundTasks, but here we'll just do it simply
        # or skip if it's too much overhead. For now, let's log everything.
        with SessionLocal() as db:
            current_user = None
            auth_header = request.headers.get("Authorization")
            
            if auth_header and auth_header.startswith("Bearer "):
                try:
                    token = auth_header.split(" ")[1]
                    # We only need the user ID to differentiate, no need for full auth logic
                    
                    payload = decode_token(token) 
                    user_id = payload.get("sub") if payload else None
                    if user_id:
                        current_user = db.query(User).filter(User.id == user_id).first()
                except Exception:
                    # Token might be expired or invalid; treat as anonymous
                    pass

            # 3. Record the metric with the User object
            # This will now automatically set 'auth_status' in your metadata
            scheme = request.url.scheme
            record_metric(
                db, 
                "api_request_duration_ms", 
                duration, 
                "ms", 
                {
                    "path": request.url.path, 
                    "method": request.method,
                    "status_code": response.status_code,
                    "secure": scheme == "https"
                },
                user=current_user
            )
        
        return response
    finally:
        performance.ACTIVE_REQUESTS -= 1

def system_monitor_task():
    """Background task to log system metrics every 60 seconds."""
    from kakuro.database import SessionLocal
    while True:
        try:
            log_system_performance(SessionLocal)
        except Exception as e:
            logger.error(f"Error in system monitor task: {e}")
        time.sleep(60)


@app.on_event("startup")
def startup_event():
    """Initialize database on startup."""
    init_db()
    
    # Manual migration: check if template_id exists in puzzles
    from sqlalchemy import inspect, text
    from kakuro.database import engine
    
    inspector = inspect(engine)
    table_names = inspector.get_table_names()
    
    with engine.connect() as conn:
        if "puzzles" in table_names:
            columns = [c["name"] for c in inspector.get_columns("puzzles")]
            if "template_id" not in columns:
                logger.info("Migrating database: Adding template_id to puzzles table")
                conn.execute(text("ALTER TABLE puzzles ADD COLUMN template_id TEXT"))
            if "difficulty_vote" not in columns:
                logger.info("Migrating database: Adding difficulty_vote to puzzles table")
                conn.execute(text("ALTER TABLE puzzles ADD COLUMN difficulty_vote INTEGER"))
            if "short_id" not in columns:
                logger.info("Migrating database: Adding short_id to puzzles table")
                conn.execute(text("ALTER TABLE puzzles ADD COLUMN short_id TEXT"))
        
        if "users" in table_names:
            columns = [c["name"] for c in inspector.get_columns("users")]
            if "is_admin" not in columns:
                logger.info("Migrating database: Adding is_admin to users table")
                conn.execute(text("ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT 0"))

        if "users" in table_names:
            columns = [c["name"] for c in inspector.get_columns("users")]
            if "verification_attempts" not in columns:
                logger.info("Migrating database: Adding verification_attempts to users table")
                conn.execute(text("ALTER TABLE users ADD COLUMN verification_attempts INTEGER DEFAULT 0"))

        if "puzzle_interactions" in table_names:
            columns = [c["name"] for c in inspector.get_columns("puzzle_interactions")]
            if "fill_count" not in columns:
                logger.info("Migrating database: Adding fill_count to puzzle_interactions table")
                conn.execute(text("ALTER TABLE puzzle_interactions ADD COLUMN fill_count INTEGER"))

        if "users" in table_names:
            columns = [c["name"] for c in inspector.get_columns("users")]
            if "total_score" not in columns:
                logger.info("Migrating database: Adding total_score to users table")
                conn.execute(text("ALTER TABLE users ADD COLUMN total_score INTEGER DEFAULT 0"))
        
        # Add times_used column to puzzle_templates for freshness tracking
        if "puzzle_templates" in table_names:
            columns = [c["name"] for c in inspector.get_columns("puzzle_templates")]
            if "times_used" not in columns:
                logger.info("Migrating database: Adding times_used to puzzle_templates table")
                conn.execute(text("ALTER TABLE puzzle_templates ADD COLUMN times_used INTEGER DEFAULT 0"))
            if "times_skipped" not in columns:
                logger.info("Migrating database: Adding times_skipped to puzzle_templates table")
                conn.execute(text("ALTER TABLE puzzle_templates ADD COLUMN times_skipped INTEGER DEFAULT 0"))
            if "difficulty_score" not in columns:
                logger.info("Migration: Adding difficulty_score and difficulty_data to templates")
                # SQLite doesn't support adding NOT NULL columns without default
                conn.execute(text("ALTER TABLE puzzle_templates ADD COLUMN difficulty_score FLOAT DEFAULT 0.0"))
                conn.execute(text("ALTER TABLE puzzle_templates ADD COLUMN difficulty_data JSON DEFAULT '{}'"))

        if "score_records" in table_names:
            columns = [c["name"] for c in inspector.get_columns("score_records")]
            if "template_id" not in columns:
                logger.info("Migrating database: Adding template_id to score_records table")
                conn.execute(text("ALTER TABLE score_records ADD COLUMN template_id TEXT"))
                conn.execute(text("UPDATE score_records SET template_id = "
                                  "(SELECT template_id FROM puzzles WHERE puzzles.id = score_records.puzzle_id)"))

        # Create score_records table if it doesn't exist
        if "score_records" not in table_names:
            logger.info("Migrating database: Creating score_records table")
            conn.execute(text("""
                CREATE TABLE score_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    puzzle_id TEXT NOT NULL,
                    template_id TEXT,
                    points INTEGER NOT NULL,
                    difficulty TEXT NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id),
                    FOREIGN KEY(puzzle_id) REFERENCES puzzles(id)
                )
            """))
            conn.execute(text("CREATE INDEX idx_score_records_user_id ON score_records(user_id)"))
            conn.execute(text("CREATE INDEX idx_score_records_created_at ON score_records(created_at)"))

        if "difficulty_stats" not in table_names:
            logger.info("Migration: Creating difficulty_stats table")
            conn.execute(text("""
                CREATE TABLE difficulty_stats (
                    difficulty TEXT PRIMARY KEY,
                    sum_scores FLOAT DEFAULT 0.0,
                    count INTEGER DEFAULT 0
                )
            """))
            # Seed initial stats so the generator doesn't crash on first run
            for d in ["very_easy", "easy", "medium", "hard"]:
                conn.execute(text("INSERT INTO difficulty_stats (difficulty, sum_scores, count) VALUES (:d, 0.0, 0)"), {"d": d})

        conn.commit()
    logger.info("Database initialized")
    
    # Start background generator
    generator_service.start(DIFFICULTY_SIZE_RANGES)
    
    # Start system monitor
    threading.Thread(target=system_monitor_task, daemon=True).start()

@app.on_event("shutdown")
def shutdown_event():
    """Stop background services."""
    generator_service.stop()

def get_base_path():
    if getattr(sys, 'frozen', False):
        # We are running in a bundle (e.g., PyInstaller)
        return sys._MEIPASS
    else:
        # We are running in a normal Python environment
        return os.path.dirname(os.path.abspath(__file__))

BASE_PATH = get_base_path()
STATIC_PATH = os.path.join(BASE_PATH, "static")

app.mount("/static", StaticFiles(directory=STATIC_PATH), name="static")

@app.get("/")
async def read_index():
    return FileResponse(os.path.join(STATIC_PATH, "index.html"))

@app.get("/google980a471043f55bb1.html")
async def google_verification2():
    return FileResponse(os.path.join(STATIC_PATH, "google980a471043f55bb1.html"))

@app.get("/google126de5fcdf27b99c.html")  # Replace with your actual filename
async def google_verification():
    return FileResponse(os.path.join(STATIC_PATH, "google126de5fcdf27b99c.html"))

@app.get("/info")
async def get_info():
    """Expose application info to the frontend."""
    return {
        "debug": config.DEBUG,
        "version": "1.0.0",
        # The frontend shows a sign-in button for these only
        "oauthProviders": [name for name, configured in (
            ("google", config.is_google_configured()),
            ("apple", config.is_apple_configured())) if configured]
    }

# Minimum white cells required to accept a puzzle
# verification fails if the puzzle is "too empty"
MIN_CELLS_MAP = {
    "very_easy": 0.15,
    "easy": 0.20,
    "medium": 0.25,
    "hard": 0.25
}

DIFFICULTY_POINTS = {
    "very_easy": 10,
    "easy": 25,
    "medium": 100,
    "hard": 250
}

DIFFICULTY_SIZE_RANGES = {
    "very_easy": (6, 9),
    "easy": (8, 10),
    "medium": (10, 12),
    "hard": (12, 14)
}

MAX_RETRIES = 20  # More retries for reliability

def validate_board(board, min_white_cells: int) -> bool:
    """Check if the board has enough white cells."""
    return len(board.white_cells) >= min_white_cells

import random

@app.get("/generate")
def generate_puzzle(width: Optional[int] = None, height: Optional[int] = None, difficulty: str = "medium"):
    """
    Generates a Kakuro puzzle using the improved CSPSolver with uniqueness guarantees.
    """
    # 0. Input Validation
    MAX_DIM = 30
    if width is not None and width > MAX_DIM:
        raise HTTPException(status_code=400, detail=f"Width cannot exceed {MAX_DIM}")
    if height is not None and height > MAX_DIM:
        raise HTTPException(status_code=400, detail=f"Height cannot exceed {MAX_DIM}")
    
    # 1. Randomize size if not specified
    if width is None or height is None:
        min_s, max_s = DIFFICULTY_SIZE_RANGES.get(difficulty, (10, 10))
        if width is None:
            width = random.randint(min_s, max_s)
        if height is None:
            height = random.randint(min_s, max_s)


    # Adjust minimum white cells relative to area
    min_ratio = MIN_CELLS_MAP.get(difficulty, 0.15)
    area = (width - 2) * (height - 2)
    min_white_cells = int(area * min_ratio)

    # 2. Generation Loop
    # The solver.generate_puzzle method has its own internal retry loop for topology/uniqueness,
    # but we add a small outer loop just in case the board geometry itself is invalid (too small).
    max_outer_retries = MAX_RETRIES
    
    for attempt in range(max_outer_retries):
        board = KakuroBoard(width, height)
        solver = CSPSolver(board)
        
        # This function now handles Topology -> Fill -> Verify -> Repair -> Repeat
        success = solver.generate_puzzle(difficulty=difficulty)
        
        if success:
            # Final validation check to ensure the puzzle isn't too trivial
            if len(board.white_cells) < min_white_cells:
                logger.debug("Too trivial, retrying...")
                #continue # Retry to get a meatier puzzle

            # Serialize
            grid_data = []
            for r in range(height):
                row_data = []
                for c in range(width):
                    cell = board.get_cell(r, c)
                    row_data.append(cell.to_dict())
                grid_data.append(row_data)

            puzzle_id = str(uuid.uuid4())
            return {
                "id": puzzle_id,
                "width": width,
                "height": height,
                "difficulty": difficulty,
                "grid": grid_data,
                "status": "started",
                "timestamp": datetime.datetime.now().isoformat()
            }
    
    # All retries failed
    raise HTTPException(status_code=500, detail="Failed to generate valid puzzle after multiple attempts. Try a different difficulty or size.")

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # Log the full error for debugging
    logger.error(f"Global exception: {exc}")
    logger.error(traceback.format_exc())
    
    # Return generic error to client unless in debug mode
    if config.DEBUG:
        return {
            "detail": f"Internal Server Error: {str(exc)}",
            "trace": traceback.format_exc().split("\n")
        }
    
    return {
        "detail": "Internal Server Error. Please contact support if this persists."
    }

class SkipRequest(BaseModel):
    template_id: str
    puzzle_id: Optional[str] = None

@app.post("/skip")
def skip_puzzle(
    request: SkipRequest,
    db: Session = Depends(get_db),
    auth_data: tuple[Optional[User], Optional[str]] = Depends(get_current_user_and_session)
):
    """Track when a user skips a puzzle without completing it."""
    current_user, session_id = auth_data
    if not request.template_id:
        return {"status": "ignored", "reason": "no_template_id"}
    
    template = db.query(PuzzleTemplate).filter(PuzzleTemplate.id == request.template_id).first()
    if template:
        template.times_skipped = (template.times_skipped or 0) + 1
        db.commit()

        # Log interaction if user is logged in and puzzle_id is available
        if current_user and request.puzzle_id and may_modify(
                db.query(Puzzle).filter(Puzzle.id == request.puzzle_id).first(), current_user):
             log_interaction(
                db=db,
                user_id=current_user.id,
                puzzle_id=request.puzzle_id,
                session_id=session_id,
                action_data={
                    "action_type": "SKIP",
                    "client_timestamp": datetime.datetime.now().isoformat(),
                    # device_type could be inferred but for now maybe skip or default
                }
            )

        return {"status": "tracked"}

    return {"status": "ignored", "reason": "template_not_found"}

class SaveRequest(BaseModel):
    id: str = Field(..., pattern=storage.SAFE_ID_PATTERN)
    width: int
    height: int
    difficulty: str
    grid: List[List[Dict]] = Field(..., max_length=50)
    userGrid: Optional[List[List[Dict]]] = Field(None, max_length=50)
    status: str
    rowNotes: List[str]
    colNotes: List[str]
    cellNotes: Dict[str, str]
    notebook: str
    rating: int
    difficultyVote: Optional[int] = None
    userComment: str
    timestamp: Optional[str] = None
    template_id: Optional[str] = None

def get_user_or_anonymous(
    request: Request,
    current_user: Optional[User] = Depends(get_current_user)
) -> Optional[User]:
    """None only for requests without credentials. An expired or revoked token is a
    401, so that its owner is not silently handled as an anonymous visitor."""
    if not current_user and request.headers.get("Authorization"):
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return current_user


def may_modify(puzzle: Optional[Puzzle], user: Optional[User]) -> bool:
    """A puzzle with an owner is writable by that owner only. Ownerless (anonymous)
    puzzles are writable by whoever knows their id."""
    return puzzle is None or puzzle.user_id is None or (user is not None and puzzle.user_id == user.id)


def add_feedback_once(puzzle: Puzzle, request: SaveRequest):
    """For printed (book) puzzles opened through the QR code by someone else: fill in
    feedback that is still empty, never overwrite anything."""
    if not puzzle.rating:
        puzzle.rating = request.rating
    if puzzle.difficulty_vote is None and request.rating:
        puzzle.difficulty_vote = request.difficultyVote
    if not puzzle.user_comment:
        puzzle.user_comment = request.userComment


@app.post("/save")
def save_puzzle_endpoint(
    request: SaveRequest,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_user_or_anonymous)
):
    """Save a puzzle. If user is authenticated, associates with their account."""
    existing = db.query(Puzzle).filter(Puzzle.id == request.id).first()
    if not may_modify(existing, current_user):
        if not existing.short_id:
            raise HTTPException(status_code=403, detail="This puzzle belongs to another user")
        add_feedback_once(existing, request)
        db.commit()
        return {"status": "success", "saved": "feedback_only"}

    # Difficulty and solved state are decided here; see kakuro/verification.py.
    template_id = existing.template_id if existing else request.template_id
    template = db.get(PuzzleTemplate, template_id) if template_id else None
    if not is_server_generated(template):
        template = None  # unknown to the server: saved, but never scored
    if template:
        difficulty = template.difficulty
    else:
        difficulty = existing.difficulty if existing else request.difficulty
    status = request.status
    if status == "solved" and not (existing and existing.status == "solved") and not solves_puzzle(
            template.grid if template else request.grid, request.userGrid):
        status = (existing.status if existing else None) or "started"

    with Timer(db, "puzzle_save_duration_ms", user=current_user):
        if current_user:
            # Database storage for authenticated users
            puzzle = db.query(Puzzle).filter(Puzzle.id == request.id).first()

            is_new_solve = False
            previous_status = None

            if puzzle:
                # Update existing
                previous_status = puzzle.status
                puzzle.grid = request.grid
                puzzle.user_grid = request.userGrid
                puzzle.status = status
                puzzle.difficulty = difficulty
                puzzle.row_notes = request.rowNotes
                puzzle.col_notes = request.colNotes
                puzzle.cell_notes = request.cellNotes
                puzzle.notebook = request.notebook
                puzzle.rating = request.rating
                puzzle.difficulty_vote = request.difficultyVote
                puzzle.user_comment = request.userComment

                is_new_solve = (status == "solved" and previous_status != "solved")
                
            else:
                # Create new
                is_new_solve = (status == "solved")  # New puzzle already solved
                previous_status = None
                
                puzzle = Puzzle(
                    id=request.id,
                    user_id=current_user.id,
                    width=request.width,
                    height=request.height,
                    difficulty=difficulty,
                    grid=request.grid,
                    user_grid=request.userGrid,
                    status=status,
                    row_notes=request.rowNotes,
                    col_notes=request.colNotes,
                    cell_notes=request.cellNotes,
                    notebook=request.notebook,
                    rating=request.rating,
                    difficulty_vote=request.difficultyVote,
                    user_comment=request.userComment,
                    template_id=request.template_id,
                    created_at=datetime.datetime.fromisoformat(request.timestamp) if request.timestamp else datetime.datetime.now(datetime.timezone.utc)
                )

                # If no template_id was provided (legacy/standalone gen), we should arguably create one
                # so this puzzle becomes shareable.
                if not request.template_id and status != 'started':
                    # Only "publish" if they've made progress or solved it, to avoid spamming templates with abandoned starts?
                    # For now, let's auto-create a template if missing, so it can be shared.
                    new_template = PuzzleTemplate(
                        width=request.width,
                        height=request.height,
                        difficulty=difficulty,
                        grid=request.grid,
                        difficulty_score=0.0,
                        difficulty_data={}
                    )
                    db.add(new_template)
                    db.flush() # get id
                    puzzle.template_id = new_template.id
                
                db.add(puzzle)
            
            # Only puzzles generated by the server score, once per user and template, also
            # if the status is reset or the puzzle is deleted and saved under a new id.
            if is_new_solve and (template is None or db.query(ScoreRecord.id).filter(
                    ScoreRecord.user_id == current_user.id,
                    or_(ScoreRecord.puzzle_id == puzzle.id,
                        ScoreRecord.template_id == template.id)).first()):
                is_new_solve = False

            if is_new_solve:
                points = DIFFICULTY_POINTS.get(puzzle.difficulty, 0)
                db.execute(
                    update(User)
                    .where(User.id == current_user.id)
                    .values(
                        kakuros_solved=User.kakuros_solved + 1,
                        total_score=User.total_score + points
                    )
                )
                
                # Create score record
                score_record = ScoreRecord(
                    user_id=current_user.id,
                    puzzle_id=puzzle.id,
                    template_id=template.id,
                    points=points,
                    difficulty=puzzle.difficulty
                )
                db.add(score_record)
            
            db.commit()
        else:
            # check if puzzle exists in DB even for anonymous users (e.g. from QR code)
            existing_puzzle = db.query(Puzzle).filter(Puzzle.id == request.id).first()
            
            if existing_puzzle:
                 # Only ownerless puzzles reach this point (see may_modify above).
                 existing_puzzle.rating = request.rating
                 existing_puzzle.difficulty_vote = request.difficultyVote
                 existing_puzzle.user_comment = request.userComment
                 # Optional: Save their grid too?
                 existing_puzzle.grid = request.grid 
                 existing_puzzle.user_grid = request.userGrid
                 existing_puzzle.status = status
                 existing_puzzle.difficulty = difficulty
                 
                 db.commit()
            else:
                 # Create new puzzle for Anonymous user
                 # This handles the case where they scan a QR code for a puzzle that wasn't "saved" to DB yet
                 # (e.g. generated on fly or old version) OR just fallback.
                 
                new_puzzle = Puzzle(
                    id=request.id,
                    user_id=None, # Assign to Anonymous
                    width=request.width,
                    height=request.height,
                    difficulty=difficulty,
                    grid=request.grid,
                    user_grid=request.userGrid,
                    status=status,
                    row_notes=request.rowNotes,
                    col_notes=request.colNotes,
                    cell_notes=request.cellNotes,
                    notebook=request.notebook,
                    rating=request.rating,
                    difficulty_vote=request.difficultyVote,
                    user_comment=request.userComment,
                    template_id=request.template_id,
                    created_at=datetime.datetime.fromisoformat(request.timestamp) if request.timestamp else datetime.datetime.now(datetime.timezone.utc)
                )
                
                 # Auto-create template if missing (same logic as above)
                if not request.template_id and status != 'started':
                    new_template = PuzzleTemplate(
                        width=request.width,
                        height=request.height,
                        difficulty=difficulty,
                        grid=request.grid,
                        difficulty_score=0.0,
                        difficulty_data={}
                    )
                    db.add(new_template)
                    db.flush()
                    new_puzzle.template_id = new_template.id

                db.add(new_puzzle)
                db.commit()

            # STILL save to file storage as backup/legacy
            data = request.model_dump()
            data.update(status=status, difficulty=difficulty)
            if not data.get("timestamp"):
                data["timestamp"] = datetime.datetime.now().isoformat()
            storage.save_puzzle(request.id, data)
    
    return {"status": "success"}


@app.get("/list_saved")
def list_saved_puzzles(
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_user_or_anonymous)
):
    """List saved puzzles. If authenticated, returns user's puzzles from DB."""
    if current_user:
        puzzles = db.query(Puzzle).filter(Puzzle.user_id == current_user.id).all()
        return [p.to_dict() for p in puzzles]
    else:
        # There is no way to tell anonymous visitors apart, so none of them gets a list.
        return []


@app.get("/load/{puzzle_id}")
def load_puzzle_endpoint(
    puzzle_id: str,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_user_or_anonymous)
):
    """Load a puzzle by ID."""
    # 1. Try loading by full UUID from DB
    puzzle = db.query(Puzzle).filter(Puzzle.id == puzzle_id).first()
    
    # 2. Try loading by short ID (case-insensitive)
    if not puzzle:
        puzzle = db.query(Puzzle).filter(func.upper(Puzzle.short_id) == puzzle_id.upper()).first()
    
    if puzzle:
        data = puzzle.to_dict()
        if not may_modify(puzzle, current_user):
            # Others may play the puzzle, but not read the owner's progress and notes.
            data.update(userGrid=None, rowNotes=[], colNotes=[], cellNotes={}, notebook="",
                        rating=0, difficultyVote=None, userComment="", status="started")
        return data
    
    # Fall back to file storage
    data = storage.load_puzzle(puzzle_id)
    if not data:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    return data


@app.delete("/delete/{puzzle_id}")
def delete_puzzle_endpoint(
    puzzle_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_required_user)
):
    """Delete one of the current user's puzzles."""
    puzzle = db.query(Puzzle).filter(
        Puzzle.id == puzzle_id,
        Puzzle.user_id == current_user.id
    ).first()
    if not puzzle:
        raise HTTPException(status_code=404, detail="Puzzle not found")
    db.delete(puzzle)
    db.commit()
    return {"status": "success"}

class InteractionLog(BaseModel):
    puzzle_id: str
    action_type: str
    row: Optional[int] = None
    col: Optional[int] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    duration_ms: Optional[int] = 0
    fill_count: Optional[int] = 0
    client_timestamp: str
    device_type: Optional[str] = "desktop"

@app.post("/log/interaction")
def log_user_interaction(
    log: InteractionLog,
    auth_data: tuple[Optional[User], Optional[str]] = Depends(get_current_user_and_session),
    db: Session = Depends(get_db)
):
    """
    Log a specific action taken by the user (move, note, delete, etc.).
    Uses the session ID from the token to link actions to a session.
    """
    user, session_id = auth_data
    user_id = user.id if user else None


    if not may_modify(db.query(Puzzle).filter(Puzzle.id == log.puzzle_id).first(), user):
        return {"status": "ignored"}

    with Timer(db, "interaction_log_duration_ms", user=user):
        log_interaction(
            db=db,
            user_id=user_id,
            puzzle_id=log.puzzle_id,
            session_id=session_id,
            action_data=log.model_dump()
        )
    return {"status": "logged"}

@app.post("/log/batch_interaction")
def log_batch_interaction(
    logs: List[InteractionLog],
    auth_data: tuple[Optional[User], Optional[str]] = Depends(get_current_user_and_session),
    db: Session = Depends(get_db)
):
    """Log multiple actions in one request (e.g. multi-select notes)."""
    user, session_id = auth_data
    user_id = user.id if user else None

    # Process all logs in a single transaction
    for log in logs:
        if not may_modify(db.query(Puzzle).filter(Puzzle.id == log.puzzle_id).first(), user):
            continue
        log_interaction(
            db=db,
            user_id=user_id,
            puzzle_id=log.puzzle_id,
            session_id=session_id,
            action_data=log.model_dump()
        )
    
    return {"status": "batch_logged"}
    
@app.get("/feed")
def get_puzzle_feed(
    difficulty: str = "medium",
    limit: int = 10,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_current_user)
):
    """
    Returns a feed of puzzles from the pre-generated pool.
    """
    logger.debug(f"Fetching feed for {difficulty} difficulty with limit {limit}")
    return fetch_new_puzzles_from_pool(db, current_user, difficulty, limit)

def fetch_new_puzzles_from_pool(db: Session, current_user: Optional[User], difficulty: str, limit: int):
    """
    Helper to fetch filtered puzzles from the template pool or generate fallbacks.
    Does NOT save 'Puzzle' instances to DB (returns dicts).
    """
    puzzles_to_return = []
    MIN_USES_FOR_QUALITY = 5   # Minimum uses before evaluating skip ratio
    MAX_SKIP_RATIO = 0.5       # Max 50% skip rate

    # query pool
    query = db.query(PuzzleTemplate).filter(
        PuzzleTemplate.difficulty == difficulty,
        SERVER_GENERATED,
        # Filter out low-quality puzzles (high skip ratio)
        # Only apply when times_used >= MIN_USES_FOR_QUALITY
        ~(
            (PuzzleTemplate.times_used >= MIN_USES_FOR_QUALITY) &
            (cast(PuzzleTemplate.times_skipped, Float) / PuzzleTemplate.times_used > MAX_SKIP_RATIO)
        )
    )

    if current_user:
        # Subquery to find template_ids that the user has already interacted with
        subquery = select(Puzzle.template_id).filter(
            Puzzle.user_id == current_user.id,
            Puzzle.template_id.isnot(None)
        )
        
        query = query.filter(~PuzzleTemplate.id.in_(subquery))
    
    # Fetch random templates from the pool
    existing_templates = query.order_by(func.random()).limit(limit).all()
    
    for tmpl in existing_templates:
        # Increment usage counter to track freshness
        tmpl.times_used = (tmpl.times_used or 0) + 1
        
        puzzles_to_return.append({
            "id": str(uuid.uuid4()), # New instance ID
            "template_id": tmpl.id,
            "width": tmpl.width,
            "height": tmpl.height,
            "difficulty": tmpl.difficulty,
            "grid": tmpl.grid,
            "status": "started",
            "timestamp": datetime.datetime.now().isoformat(),
            "source": "pool"
        })
    
    # Commit the times_used increments
    if existing_templates:
        db.commit()
    
    # 2. GENERATE FALLBACK if pool is empty or user exhausted it
    needed = limit - len(puzzles_to_return)
    if needed > 0:
        logger.info(f"Pool exhausted (needed {needed}), generating fallback...")
        min_s, max_s = DIFFICULTY_SIZE_RANGES.get(difficulty, (10, 10))
        min_white = MIN_CELLS_MAP.get(difficulty, 12)
        
        for _ in range(needed):
            w = random.randint(min_s, max_s)
            h = random.randint(min_s, max_s)
            
            tmpl = generator_service.generate_single_puzzle(db, difficulty, None, height=h, width=w)
            if not tmpl:
                continue
          
            db.commit() 
            
            puzzles_to_return.append({
                    "id": str(uuid.uuid4()),
                    "template_id": tmpl.id,
                    "width": tmpl.width,
                    "height": tmpl.height,
                    "difficulty": tmpl.difficulty,
                    "grid": tmpl.grid,
                    "status": "started",
                    "timestamp": datetime.datetime.now().isoformat(),
                    "source": "generated_on_demand"
                })
    
    return puzzles_to_return


@app.get("/solution/{puzzle_id}")
def solution_redirect(puzzle_id: str):
    """
    Redirects to the main app with the solution_id parameter.
    This allows the frontend to load and display the specific puzzle/solution.
    """
    logger.debug(f"Redirecting to solution: {puzzle_id}")
    return RedirectResponse(url=f"/?solution_id={puzzle_id}")


@app.get("/reset-password")
def reset_password_redirect(token: str):
    """
    Redirects to the main app with the reset_token parameter.
    """
    return RedirectResponse(url=f"/?reset_token={token}")


@app.post("/api/generate-book")
def generate_book_endpoint(
    settings: BookSettings,
    request: Request,
    current_user: User = Depends(get_required_user),
    db: Session = Depends(get_db)
):
    """
    Generates a PDF book for the user with puzzles from the pool.
    """
    # Log the book generation request
    from kakuro.performance import log_auth_attempt
    log_auth_attempt(
        db, 
        current_user.email, 
        "BOOK_DOWNLOAD", 
        "SUCCESS", 
        request, 
        user_id=current_user.id,
        reason=f"Generated book with {settings.num_puzzles} puzzles ({settings.difficulty})"
    )

    difficulty = settings.difficulty
    num_puzzles = settings.num_puzzles
    # 1. Fetch puzzles from the pool (filtered for this user)
    # This ensures no duplicates seen before.
    puzzle_dicts = fetch_new_puzzles_from_pool(db, current_user, difficulty, limit=num_puzzles)
    
    # 2. Save them to the DB as 'Puzzle' instances representing this user's book
    saved_puzzles_data = []
    
    for p_data in puzzle_dicts:
        # Create user puzzle entry
        short_id = generate_short_id()
        
        new_puzzle = Puzzle(
            id=p_data['id'],
            short_id=short_id,
            template_id=p_data['template_id'],
            user_id=current_user.id,
            width=p_data['width'],
            height=p_data['height'],
            difficulty=p_data['difficulty'],
            grid=p_data['grid'],
            status="book", # Distinguish from 'started'? Or just 'started'.
            rating=0
        )
        db.add(new_puzzle)
        p_data['short_id'] = short_id # Pass it to the PDF generator
        saved_puzzles_data.append(p_data)
        
    db.commit()
    
    # 3. Generate PDF
    pdf_buffer = io.BytesIO()
    
    base_url = config.APP_HOST
    if not base_url.startswith("http"):
        base_url = f"http://{base_url}" 
    
    book_gen.generate_pdf(saved_puzzles_data, file_obj=pdf_buffer, base_url=base_url, puzzles_per_page=settings.puzzles_per_page)
    
    pdf_buffer.seek(0)
    
    return StreamingResponse(
        pdf_buffer, 
        media_type="application/pdf", 
        headers={"Content-Disposition": "attachment; filename=kakuro_book.pdf"}
    )

@app.get("/leaderboard/all-time")
def get_all_time_leaderboard(db: Session = Depends(get_db)):
    """Fetch top 50 users by total score."""
    top_users = db.query(User).filter(User.username.isnot(None))\
        .order_by(User.total_score.desc()).limit(50).all()
    
    return [
        {
            "username": u.username,
            "score": u.total_score,
            "solved": u.kakuros_solved,
            "avatar": u.avatar_url
        } for u in top_users
    ]

@app.get("/leaderboard/monthly")
def get_monthly_leaderboard(db: Session = Depends(get_db)):
    """Fetch top users based on points earned in the current month."""
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    # Start of the current month
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    
    from sqlalchemy import func
    from kakuro.models import ScoreRecord
    
    # Query to sum points per user for the current month
    monthly_scores = db.query(
        User.username,
        User.avatar_url,
        func.sum(ScoreRecord.points).label("monthly_points"),
        func.count(ScoreRecord.id).label("monthly_solved")
    ).join(ScoreRecord, User.id == ScoreRecord.user_id)\
     .filter(ScoreRecord.created_at >= start_of_month, User.username.isnot(None))\
     .group_by(User.id)\
     .order_by(desc("monthly_points"))\
     .limit(50).all()
    
    return [
        {
            "username": s.username,
            "score": int(s.monthly_points),
            "solved": s.monthly_solved,
            "avatar": s.avatar_url
        } for s in monthly_scores
    ]

def open_browser(url: str):
    """Wait for the server to start and then open the browser."""
    time.sleep(1.5)  # Give the server a moment to start
    webbrowser.open(url)

if __name__ == "__main__":
    host = "0.0.0.0" 
    port = 8000
    url = config.APP_HOST
    
    try:
        # Check if we're running as a bundle to disable reload
        is_frozen = getattr(sys, 'frozen', False)
        
        # Open browser in a separate thread
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        
        if is_frozen:
            # Pass app object directly to avoid import issues in frozen environment
            uvicorn.run(app, host=host, port=port, reload=False)
        else:
            uvicorn.run("main:app", host=host, port=port, reload=True)
            
    except Exception as e:
        # Log error to file if startup fails in frozen mode
        if getattr(sys, 'frozen', False):
            with open("startup_error.log", "w") as f:
                import traceback
                f.write(traceback.format_exc())
        raise e
