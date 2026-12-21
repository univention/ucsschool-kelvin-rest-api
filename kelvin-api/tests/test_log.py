# SPDX-FileCopyrightText: 2026 Univention GmbH
# SPDX-License-Identifier: AGPL-3.0-only

import logging
from collections.abc import Iterator

import pytest
from loguru import logger as loguru_logger

from ucsschool.kelvin.service.log import LoguruPropagateHandler


@pytest.fixture
def propagating_loguru() -> Iterator[None]:
    # Every started lifespan has added one already.
    loguru_logger.remove()
    handler_id = loguru_logger.add(LoguruPropagateHandler(), format="{message}", level=0)
    yield
    loguru_logger.remove(handler_id)


def test_loguru_records_follow_the_level_of_the_standard_logger(
    propagating_loguru: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=__name__):
        loguru_logger.debug("hidden {}", 1)
        loguru_logger.info("shown {}", 2)
    assert [(record.name, record.levelno, record.getMessage()) for record in caplog.records] == [
        (__name__, logging.INFO, "shown 2")
    ]
