import os
import shutil
import tempfile

import aiosqlite
import httpx
import pytest

# Redirect asset directories to a session-scoped temp dir so tests never
# pollute the real assets/ directory.
_assets_tmp = tempfile.mkdtemp(prefix="focus_test_assets_")
os.environ["FOCUS_ASSETS_DIR"] = _assets_tmp
# Sandbox env var — checked by require_assets_sandbox() before any destructive
# filesystem ops.  Using an env var (not a file marker) prevents the cleanup
# function itself from accidentally deleting the marker.
os.environ["_FOCUS_ASSETS_SANDBOX"] = "1"


def pytest_configure(config):
    """Abort the session if the asset sandbox isn't active."""
    from tests.helpers import require_assets_sandbox
    require_assets_sandbox()


@pytest.fixture(scope="session", autouse=True)
def _cleanup_assets():
    yield
    shutil.rmtree(_assets_tmp, ignore_errors=True)


@pytest.fixture
def tmp_test_dir():
    """A scratch directory on the system temp volume.

    Not inside the repo: building a fresh SQLite database costs ~45ms on the
    project's filesystem and ~3ms on tmpfs, which is the whole per-test fixture
    budget. Leftover databases also pollute the tree when a run is killed.
    """
    path = tempfile.mkdtemp(prefix="focus_test_")
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
async def client(tmp_test_dir):
    """Create an async HTTP client with a fresh isolated database per test."""
    path = os.path.join(tmp_test_dir, "test.db")
    backups_dir = os.path.join(tmp_test_dir, "backups")
    os.makedirs(backups_dir, exist_ok=True)
    old_backups = os.environ.get("FOCUS_BACKUPS_DIR")
    os.environ["FOCUS_BACKUPS_DIR"] = backups_dir

    from focus.core.database import SCHEMA
    from focus.db.themes import seed_builtin_themes

    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        await db.executescript(SCHEMA)
        await seed_builtin_themes(db)
        await db.execute(
            "INSERT INTO personas (id, name, description, avatar_path, created_at) "
            "VALUES ('default-persona', 'User', '', NULL, '2000-01-01T00:00:00+00:00')"
        )
        await db.commit()

    from focus.core.database import get_db
    from main import app

    async def override_get_db():
        async with aiosqlite.connect(path) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA foreign_keys=ON")
            yield conn

    app.dependency_overrides[get_db] = override_get_db

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    app.dependency_overrides.clear()
    if old_backups is None:
        os.environ.pop("FOCUS_BACKUPS_DIR", None)
    else:
        os.environ["FOCUS_BACKUPS_DIR"] = old_backups
