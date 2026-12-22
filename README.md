# Kakuro Puzzle Generator & Solver

A robust, full-stack Kakuro puzzle platform featuring a sophisticated procedural generation engine and an interactive web-based interface. This tool provides puzzles of varying difficulties, a uniqueness check, and a library for saving progress (login required).

---

## 🚀 Getting Started

### Prerequisites

- **Python 3.12+**
- [**uv**](https://docs.astral.sh/uv/)
- A C++17 compiler (for the accelerated generator)

### Installation

```bash
git clone https://github.com/Znerual/KakuroGenerator.git
cd KakuroGenerator
uv sync
```

`uv sync` also builds the C++ extension (CMake is fetched as a build dependency) and places it in `python/`.

### Running the Tool

#### 1. As an Executable
If you have a pre-built executable, run it (`KakuroGenerator.exe` on Windows). The application is served at `http://localhost:8000`.

#### 2. From Source (Development)
From the repository root:

```bash
DEBUG=true APP_HOST=http://localhost:8000 uv run python main.py
```

The server listens on `http://localhost:8000`. Port 8008 is only used by the local HTTPS proxy described in [RUNNING.md](RUNNING.md).

### Configuration

Environment variables, or a `.env` file in the repository root:

| Variable | Meaning |
|---|---|
| `JWT_SECRET_KEY` | Signs login tokens. **Required in production**: without it the server only starts with `DEBUG=true`, with `APP_HOST` on localhost, or as packaged executable. |
| `APP_HOST` | Public URL, used in links and OAuth redirects. |
| `DEBUG` | `true` for local development (open CORS, verification codes printed). |
| `DATABASE_URL` | Default `sqlite:///./kakuro.db`. |
| `RESEND_API_KEY`, `RESEND_FROM_EMAIL` | E-mail delivery. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `FACEBOOK_CLIENT_ID`, `FACEBOOK_CLIENT_SECRET`, `APPLE_CLIENT_ID`, `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY` | OAuth providers. |

### Google and Apple sign-in

The buttons appear only for providers that are fully configured.

- **Google**: set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` of an OAuth web client and register `<APP_HOST>/auth/google/callback` as redirect URI.
- **Apple**: set `APPLE_CLIENT_ID` (the Services ID), `APPLE_TEAM_ID`, `APPLE_KEY_ID` and `APPLE_PRIVATE_KEY` and register `<APP_HOST>/auth/apple/callback` as return URL. Apple requires HTTPS.

Accounts created this way have no username. The page asks for one after sign-in until it is chosen; without one the account is not on the leaderboards.

The tests replace the providers; neither flow has been run against the real services.

### Scores

The server decides difficulty and solved state from the puzzles it generated. Puzzles it does not know, including those from `/generate`, can be saved but earn no points. The browser receives the solution for the Check function, so scores are not proof against a determined cheater.

---

## Tests

```bash
uv run pytest
```

The tests use a temporary database and need no running server. The frontend escaping tests need `node` and are skipped without it.
The scripts in `scripts/` are manual checks: `check_api.py` and `check_auth.py` need a running server, `check_mail.py` sends real e-mail.

---

## Recompile Extensions

After changing the C++ sources:

```bash
uv sync --reinstall-package kakuro
```

`setup.py` can also be called directly; CMake is not part of the runtime environment, so either have it installed or add it:

```bash
uv run --with cmake python setup.py build_ext --inplace
```

## Build wheel

```bash
uv run --with cmake python setup.py bdist_wheel
```

For all Python versions and platforms (needs Docker):

```bash
uv run cibuildwheel --platform linux
```

## 📦 Packaging (Build your own executable)

If you want to create a standalone `.exe` for distribution:

1.  **Start in the repository root**.
2.  **Run the packaging script**:
    ```bash
    uv run python package_app.py
    ```
    This script will:
    - Install `PyInstaller` if it's missing.
    - Bundle the `static` folder and the Python backend into a single file.
    - Generate the executable in the `dist` directory.

> [!NOTE]
> The generated executable will store puzzles in a `saved_puzzles` folder located in the same directory as the `.exe`.

---

## 🧩 Features

- **Procedural Generation**: Puzzles are generated using a combination of topological randomization and constraint satisfaction.
- **Variable Difficulty**: Choose from `Very Easy`, `Easy`, `Medium`, and `Hard`, affecting grid size and clue complexity.
- **Interactive Board**: Number input, arrow key navigation, and real-time error checking.
- **Check Functionality**: Validate your solution against the generated answer key.
- **Puzzle Library**: Logged-in users can save their progress and resume later. Includes a thumbnail preview of saved puzzles.
- **Marginal Notes**: Specialized fields for row and column annotations to help solve complex puzzles.

---

## 🛠️ How it Works

The tool utilizes a multi-phase generation pipeline to ensure high-quality, solvable Kakuro puzzles.

### 1. Topology Generation
The "skeleton" of the puzzle is created with several constraints:
- **Rotational Symmetry**: The board is generated with 180° rotational symmetry for a classic aesthetic.
- **Connectivity**: A Breadth-First Search (BFS) ensures that all white cells form a single connected component.
- **Stabilization**: An iterative process fixes "single runs" (runs of length 1) to ensure every sector is at least 2 cells long.
- **Sector Limiting**: To aid solvability and uniqueness, the generator can limit the maximum length of any row or column sector.

### 2. Constraint Satisfaction Problem (CSP) Solver
Once the topology is set, the grid is filled using a custom CSP solver:
- **Backtracking Search**: An optimized recursion fills cells with numbers 1-9.
- **MRV Heuristic**: The "Minimum Remaining Values" heuristic is used to select the next cell to fill, significantly pruning the search space.
- **Consistency Checks**:
    - **Uniqueness**: Each number must be unique within its horizontal and vertical sector.
    - **Arithmetic Summary**: Once a sector is fully filled, the sum must match the pre-calculated clue.

### 3. Iterative Uniqueness Refinement (Advanced)
The generator then verifies the puzzle (the search is bounded by a node limit, so uniqueness is checked but not proven):
- It attempts to find a *different* solution to the generated clues.
- If an alternate solution is found, the tool **tightens constraints** by splitting long sectors or adding strategically placed blocks at intersections.
- The process repeats until no second solution is found or the retry limit is reached.

---

## 📂 Project Structure

- `main.py`: FastAPI application and API endpoints.
- `python/`: the `kakuro` package (accounts, database, routes, storage, pure-Python generator).
- `python/kakuro.py`, `python/solver.py`: topology generation and CSP solver (fallback without C++).
- `cpp/`: C++ generator and its Python bindings.
- `static/`: frontend assets (HTML, CSS, JS).
- `tests/`, `scripts/`: automated tests and manual checks.

---

## 📝 License

This project is open-source and available under the MIT License.
