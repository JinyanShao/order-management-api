"""Small in-process worker; database locks allow multiple API processes."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from order_api.core.config import get_settings
from order_api.core.database import SessionLocal
from order_api.middleware.public_demo import public_demo_is_active, remove_old_demo_workspaces
from order_api.services.deliveries import dispatch_due
from order_api.services.exceptions import detect_stalls
from order_api.services.orders import expire_holds

logger = logging.getLogger(__name__)


def run_cycle() -> None:
    if get_settings().public_demo and not public_demo_is_active():
        return
    # A failed sweep must not poison the session or starve unrelated jobs.
    for job in (expire_holds, detect_stalls, dispatch_due):
        try:
            with SessionLocal() as db:
                job(db)
        except Exception:
            logger.exception("Maintenance job %s failed; retrying next tick", job.__name__)
    if get_settings().public_demo:
        try:
            remove_old_demo_workspaces()
        except Exception:
            logger.exception("Demo workspace cleanup failed")


async def poll(stop: asyncio.Event) -> None:
    while not stop.is_set():
        await asyncio.to_thread(run_cycle)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not get_settings().worker_enabled:
        yield
        return
    stop = asyncio.Event()
    task = asyncio.create_task(poll(stop))
    try:
        yield
    finally:
        stop.set()
        await task
