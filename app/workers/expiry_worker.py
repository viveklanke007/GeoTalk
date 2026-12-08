import asyncio
import logging
from typing import Optional, List
import anyio
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.services.expiry_service import expire_overdue_rooms
from app.websocket.chat import manager

logger = logging.getLogger("zonetalk.expiry_worker")
settings = get_settings()


class ExpiryWorker:
    """
    Lightweight, asynchronous background worker that periodically identifies overdue
    rooms, marks them as EXPIRED, cleans up temporary room content, and notifies
    connected WebSocket participants.

    Concurrency & Multi-Process Safety:
    - Runs as an in-process background task within the FastAPI lifespan context.
    - If multiple application processes run (e.g. multi-worker Uvicorn deployment),
      each process runs its own worker loop independently.
    - Duplicate processing and race conditions are strictly prevented at the database
      layer using database row/document locking with `with_for_update`.
    - If Worker A selects a batch of overdue rooms, Worker B will skip those locked rows
      without blocking or waiting, preventing duplicated cleanup or conflicting updates.
    - Synchronous database queries and deletions are offloaded to worker threads via
      `anyio.to_thread.run_sync`, keeping the FastAPI async event loop fully responsive.
    """

    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> Optional[asyncio.Task]:
        """Starts the background worker task if not already running."""
        if self.is_running:
            return self._task

        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="zonetalk-expiry-worker")
        logger.info("ExpiryWorker started successfully.")
        return self._task

    async def stop(self):
        """Cleanly cancels and awaits the background worker task."""
        if not self._task:
            return

        logger.info("Stopping ExpiryWorker...")
        if self._stop_event:
            self._stop_event.set()
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Error while stopping ExpiryWorker: {e}", exc_info=True)
        finally:
            self._task = None
            logger.info("ExpiryWorker stopped cleanly.")

    async def _run_loop(self):
        """Continuous execution loop checking overdue rooms at configurable intervals."""
        interval = float(settings.EXPIRY_WORKER_INTERVAL_SECONDS)
        while not self._stop_event.is_set():
            try:
                # Offload synchronous database batch processing to worker thread
                expired_room_ids = await anyio.to_thread.run_sync(
                    self.process_overdue_rooms_batch,
                    settings.EXPIRY_WORKER_BATCH_SIZE
                )

                # Broadcast closure notification to connected WebSocket participants
                for room_id in expired_room_ids:
                    try:
                        await manager.notify_and_close_room(room_id, "Room has expired.")
                    except Exception as bcast_err:
                        logger.error(f"Error broadcasting expiry for room {room_id}: {bcast_err}")

            except asyncio.CancelledError:
                break
            except Exception as err:
                logger.error(f"Transient error in ExpiryWorker loop: {err}", exc_info=True)

            try:
                # Sleep until next check or until stop event is signaled
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                break

    @staticmethod
    def process_overdue_rooms_batch(batch_size: int = 50) -> List[int]:
        """
        Processes a bounded batch of overdue active rooms in an isolated database session.
        Uses 'FOR UPDATE SKIP LOCKED' to prevent duplicate processing across concurrent workers.
        Returns list of newly expired room IDs.
        """
        db: Session = SessionLocal()
        try:
            return expire_overdue_rooms(db, batch_size=batch_size)
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to process overdue rooms batch: {e}", exc_info=True)
            return []
        finally:
            db.close()


expiry_worker = ExpiryWorker()
