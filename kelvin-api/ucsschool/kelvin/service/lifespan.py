# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import gc
import logging
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import AsyncIterator, Callable

import orjson
from fastapi import FastAPI, HTTPException
from kelvin_connector.sync import SynchronizationManager
from psycopg.types.json import set_json_loads
from ucsschool_objects.core.adapters.sqlalchemy import (
    DatabaseSettings,
    build_engine,
    build_kelvin_storage_session_factory,
    sqlalchemy_mapper_factory,
)

from ..config import UDM_MAPPING_CONFIG, load_configurations
from ..database import get_database_url
from ..direct_write import DirectWriter
from ..import_config import get_import_config
from .dependency import check_db_compatibility
from .log import setup_logging


def load_configs(logger: logging.Logger) -> None:
    load_configurations()
    logger.info("UDM mapping configuration: %s", UDM_MAPPING_CONFIG)


def log_version(app: FastAPI, logger: logging.Logger) -> None:
    logger.info("Started %s version %s.", app.title, app.version)


def configure_json_decoding() -> None:
    """Decode PostgreSQL json/jsonb with orjson instead of the stdlib.

    Every user, group and school row carries a ``udm_properties`` jsonb
    column, so a collection response decodes one document per object.

    psycopg reads this when it builds a loader, so it has to be set before the
    first query runs.
    """
    set_json_loads(orjson.loads)


GC_THRESHOLDS = (50_000, 20, 100)


def tune_garbage_collection() -> None:
    """Make full garbage collections rare and keep startup objects out of them.

    A collection response allocates hundreds of thousands of objects. With
    CPython's default thresholds that triggers several full collections per
    request, each of which scans the whole heap. Everything created during
    startup lives as long as the worker, so frozen it is never scanned again.
    Startup garbage is collected first, as frozen garbage is never freed.

    Call it last during startup: objects created after the freeze are tracked.
    """
    gc.set_threshold(*GC_THRESHOLDS)
    gc.collect()
    gc.freeze()


def build_app_lifespan(logger: logging.Logger) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging()
        load_configs(logger)
        get_import_config()
        log_version(app, logger)
        configure_json_decoding()
        settings = DatabaseSettings(url=get_database_url())
        engine = build_engine(settings)
        app.state.db_engine = engine
        storage_session_factory = build_kelvin_storage_session_factory(engine)
        app.state.storage_session_factory = storage_session_factory
        app.state.direct_writer = DirectWriter(
            storage_session_factory,
            SynchronizationManager(storage_session_factory, sqlalchemy_mapper_factory),
        )

        # A separate engine/pool dedicated to /health: business traffic never
        # checks out a connection from it, so a timeout on it can only mean
        # the database itself is unreachable, never business-traffic pool
        # contention (see check_health_db_compatibility).
        health_check_engine = build_engine(
            DatabaseSettings(url=get_database_url(), pool_size=1, max_overflow=0)
        )
        app.state.health_check_db_engine = health_check_engine

        try:
            await check_db_compatibility(engine)
        except HTTPException as exc:
            raise RuntimeError(str(exc.detail)) from exc
        tune_garbage_collection()
        yield
        await engine.dispose()
        await health_check_engine.dispose()

    return lifespan
