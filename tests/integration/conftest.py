"""Session-scoped local seed cache for integration tests.

Copies ``data_pool/`` once from the workspace (which may live on a slow 9P/WSL
network mount) into local temporary storage and seeds a template SQLite
``demo_warehouse.db`` once per pytest session. Individual tests can then call
:func:`clone_seed_env` (or use the ``seeded_env`` fixture) to copy from local
temp storage into ``tmp_path`` with negligible I/O overhead.
"""

from __future__ import annotations

import atexit
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = REPO_ROOT / "data_pool"
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from seed_demo_warehouse import seed_demo_warehouse  # noqa: E402


@dataclass(frozen=True)
class LocalSeedCache:
    """Paths to the session-scoped local copies of seed assets."""

    root: Path
    data_pool: Path
    demo_db: Path


_SESSION_CACHE: LocalSeedCache | None = None


def _build_local_seed_cache(base_dir: Path) -> LocalSeedCache:
    pool_dir = base_dir / "data_pool"
    if pool_dir.exists():
        shutil.rmtree(pool_dir)
    shutil.copytree(SEED_DIR, pool_dir)
    demo_db = seed_demo_warehouse(base_dir / "demo_warehouse.db")
    return LocalSeedCache(root=base_dir, data_pool=pool_dir, demo_db=demo_db)


def _get_or_create_session_cache() -> LocalSeedCache:
    global _SESSION_CACHE
    if _SESSION_CACHE is None or not _SESSION_CACHE.demo_db.exists():
        temp_root = Path(tempfile.mkdtemp(prefix="oda_seed_cache_"))
        atexit.register(shutil.rmtree, temp_root, True)
        _SESSION_CACHE = _build_local_seed_cache(temp_root)
    return _SESSION_CACHE


@pytest.fixture(scope="session", autouse=True)
def local_seed_cache(tmp_path_factory: pytest.TempPathFactory) -> LocalSeedCache:
    """Copy ``data_pool/`` and seed ``demo_warehouse.db`` once into local temp."""
    global _SESSION_CACHE
    base_dir = tmp_path_factory.mktemp("oda_seed_cache")
    _SESSION_CACHE = _build_local_seed_cache(base_dir)
    return _SESSION_CACHE


def clone_seed_env(
    tmp_path: Path,
    cache: LocalSeedCache | None = None,
) -> tuple[Path, Path]:
    """Fast-clone ``data_pool/`` and ``demo_warehouse.db`` from local temp into ``tmp_path``."""
    active_cache = cache or _get_or_create_session_cache()
    pool_dir = tmp_path / "data_pool"
    demo_db = tmp_path / "demo_warehouse.db"
    shutil.copytree(active_cache.data_pool, pool_dir)
    shutil.copy2(active_cache.demo_db, demo_db)
    return pool_dir, demo_db


@pytest.fixture
def seeded_env(
    tmp_path: Path,
    local_seed_cache: LocalSeedCache,
) -> tuple[Path, Path]:
    """Per-test fixture returning locally cloned ``(pool_dir, demo_db)``."""
    return clone_seed_env(tmp_path, local_seed_cache)
