"""One scheduled owner evaluator with transactional rule locks and bounded work per tick."""

import asyncio
import logging
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from factorix.platform.db import session_factory
from factorix.platform.errors import AppError

from .service import tick

logger = logging.getLogger(__name__)


async def run_alarms():
    generation = uuid4()
    while True:
        try:
            async with session_factory()() as session:
                count = await tick(session, generation)
                await session.commit()
            delay = 0.05 if count == 100 else (0.25 if count else 0.5)
        except (SQLAlchemyError, AppError, ValueError):
            logger.exception("Alarm evaluation batch failed")
            delay = 1.0
        await asyncio.sleep(delay)
