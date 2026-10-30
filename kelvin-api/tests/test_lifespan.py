# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import gc
import logging
import sqlite3
import sys
import weakref
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import make_url

from ucsschool.kelvin.service import lifespan as lifespan_module
from ucsschool.kelvin.service.lifespan import GC_THRESHOLDS, build_app_lifespan

HEAD_REVISION = "revision_123"


def _set_db_revision(db_path: Path, revision: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        connection.execute("INSERT INTO alembic_version VALUES (?)", (revision,))


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "kelvin.sqlite"


@pytest.fixture(autouse=True)
def _stub_non_db_startup_steps(monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
    monkeypatch.setattr(lifespan_module, "load_configs", lambda logger: None)
    monkeypatch.setattr(lifespan_module, "get_import_config", lambda: None)
    monkeypatch.setattr(lifespan_module, "log_version", lambda app, logger: None)
    monkeypatch.setattr(
        lifespan_module, "get_database_url", lambda: make_url(f"sqlite+aiosqlite:///{db_path}")
    )


@pytest.fixture
def app() -> FastAPI:
    return FastAPI(lifespan=build_app_lifespan(logging.getLogger(__name__)))


@patch("ucsschool.kelvin.service.dependency._get_alembic_head_revision", return_value=HEAD_REVISION)
def test_lifespan_starts_up_when_db_is_compatible(
    _mock_get_head: MagicMock, db_path: Path, app: FastAPI
) -> None:
    _set_db_revision(db_path, HEAD_REVISION)

    with TestClient(app):
        assert app.state.db_engine is not None
        assert app.state.health_check_db_engine is not None
        assert app.state.health_check_db_engine is not app.state.db_engine


@pytest.mark.xfail(
    (3, 14, 0) <= sys.version_info[:3] < (3, 14, 5),
    reason="CPython 3.14.0 to 3.14.4 ignore threshold2 and report it as 0",
    strict=True,
)
@patch("ucsschool.kelvin.service.dependency._get_alembic_head_revision", return_value=HEAD_REVISION)
def test_lifespan_tunes_garbage_collection(
    _mock_get_head: MagicMock, db_path: Path, app: FastAPI
) -> None:
    _set_db_revision(db_path, HEAD_REVISION)
    gc.unfreeze()

    with TestClient(app):
        assert gc.get_threshold() == GC_THRESHOLDS
        assert gc.get_freeze_count() > 0


class _Node:
    next: "_Node"


@patch("ucsschool.kelvin.service.dependency._get_alembic_head_revision", return_value=HEAD_REVISION)
def test_lifespan_frees_startup_garbage_before_freezing(
    _mock_get_head: MagicMock, db_path: Path, app: FastAPI
) -> None:
    _set_db_revision(db_path, HEAD_REVISION)
    gc.unfreeze()
    cycle = _Node()
    cycle.next = cycle
    cycle_ref = weakref.ref(cycle)
    del cycle

    gc.disable()
    try:
        with TestClient(app):
            assert cycle_ref() is None
    finally:
        gc.enable()


@patch("ucsschool.kelvin.service.dependency._get_alembic_head_revision", return_value=HEAD_REVISION)
def test_lifespan_fails_fast_when_db_is_not_migrated(
    _mock_get_head: MagicMock, db_path: Path, app: FastAPI
) -> None:
    # db_path is never populated, so the alembic_version table doesn't exist.
    with pytest.raises(RuntimeError, match="This instance is deprecated"):
        with TestClient(app):
            pass
