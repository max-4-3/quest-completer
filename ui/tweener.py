import asyncio
import contextlib

import rich.progress


class ProgressTweener:
    _STOP = object()

    def __init__(self, progress: rich.progress.Progress, speed: float = 0.1) -> None:
        self._progress = progress
        self._speed = speed
        self._easing = 8

        self._queue: asyncio.Queue[object | tuple[rich.progress.TaskID, str, int, int]] = asyncio.Queue()
        self._current: dict[rich.progress.TaskID, int] = {}
        self._worker: asyncio.Task | None = None

    def push(self, task_id: rich.progress.TaskID, name: str, done: int, total: int) -> None:
        self._queue.put_nowait((task_id, name, total, done))

    def finish(self, task_id: rich.progress.TaskID) -> None:
        if task_id in self._progress.task_ids:
            self._queue.put_nowait((task_id, None, 100, 100))

    async def join(self) -> None:
        await self._queue.join()

    async def start(self):
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._worker is None: return
        await self._queue.put(self._STOP)
        await self._queue.join()
        await self._worker
        self._worker = None

    async def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._worker

            self._worker = None

    async def __aenter__(self) -> "ProgressTweener":
        await self.start()
        return self

    async def __aexit__(self, exc_type, *_) -> None:
        if exc_type is None:
            await self.stop()
        else:
            await self.cancel()

    async def _run(self):
        while True:
            item = await self._queue.get()
            try:
                if item is self._STOP:
                    return

                if isinstance(item, tuple):
                    _id, name, total, done = item
                    await self._tween(_id, name, total, done)
            except Exception:
                pass
            finally:
                self._queue.task_done()

    async def _tween(self, task_id: rich.progress.TaskID, name: str | None, total: int, done: int) -> None:
        if task_id not in self._progress.task_ids:
            return

        current = self._current.get(task_id, 0)

        # Static fields are applied immediately
        if name is not None:
            self._progress.update(task_id, description=name, total=total)
        else:
            self._progress.update(task_id, total=total)

        while current < done:
            current = min(done, current + max(1, (done - current) // self._easing))
            self._current[task_id] = current
            self._progress.update(task_id, completed=current)
            await asyncio.sleep(self._speed)

        self._current[task_id] = done

        if done >= total:
            self._progress.remove_task(task_id)
            self._current.pop(task_id, None)
