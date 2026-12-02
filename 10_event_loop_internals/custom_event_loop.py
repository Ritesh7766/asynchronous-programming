from collections import deque
import heapq
from itertools import count
import selectors
import time
from typing import Any, Callable, Coroutine


class Future:
    """
    Represents an eventual result resolved
    by a callback on the event loop
    """
    def __init__(self, loop: "MyEventLoop"):
        self._loop = loop
        self._done = False
        self._result: Any = None
        self._exception: BaseException | None = None
        self._callbacks: list[Callable[["Future"], None]] = []

    def done(self) -> bool:
        return self._done

    def add_done_callback(self, cb: Callable[["Future"], None]) -> None:
        if self._done:
            self._loop.call_soon(cb, self)
        else:
            self._callbacks.append(cb)

    def set_result(self, result: Any) -> None:
        if self._done:
            raise RuntimeError("Future already resolved")
        self._result = result
        self._done = True
        for cb in self._callbacks:
            self._loop.call_soon(cb, self)
        self._callbacks.clear()

    def set_exception(self, exc: BaseException) -> None:
        if self._done:
            raise RuntimeError("Future already resolved")
        self._exception = exc
        self._done = True
        for cb in self._callbacks:
            self._loop.call_soon(cb, self)
        self._callbacks.clear()
        
    def result(self) -> Any:
        if not self._done:
            raise RuntimeError("Result is not ready")
        if self._exception is not None:
            raise self._exception
        return self._result

    def __await__(self):
        if not self._done:
            yield self
        return self.result()


class Task(Future):
    """
    Drives a coroutine forward step-by-step each
    time an awaited future resolves
    """
    def __init__(
        self,
        coro: Coroutine[Any, Any, Any],
        loop: "MyEventLoop",    
    ):
        super().__init__(loop)
        self.coro = coro
        self._loop.call_soon(self._step)

    def _step(self, exc: BaseException | None = None) -> None:
        try:
            if exc is not None:
                yielded = self._coro.throw(exc)
            else:
                yielded = self._coro.send(None)
        except StopIteration as stop:
            self.set_result(stop.value)
            return
        except BaseException as err:
            self.set_exception(err)
            return

        if isinstance(yielded, Future):
            yielded.add_done_callback(self._wakeup)
        else:
            self._loop.call_soon(
                self._step,
                RuntimeError(f"Task awaited an unnsupported object")
            )

    def _wakeup(self, fut: Future) -> None:
        try:
            fut.result()
        except BaseException as exc:
            self._step(exc)
        else:
            self._step()


class MyEventLoop:
    def __init__(self):
        self._ready: deque[
            tuple[Callable[..., Any], tuple[Any, ...]]
        ] = deque()
        self._scheduled: list[
            tuple[float, int, Callable[..., Any], tuple[Any, ...]]
        ] = []
        self._seq = count()
        self._selector = selectors.DefaultSelector()
        self._stopping = False

    def call_soon(self, cb: Callable[..., Any], *args: Any) -> None:
        self._ready.append((cb, args))

    def call_later(
        self, delay: float, cb: Callable[..., Any], *args: Any
    ) -> None:
        deadline = time.monotonic() + max(0.0, delay)
        heapq.heappush(
            self._scheduled, (deadline, next(self._seq), cb, args)
        )

    def create_task(self, coro: Coroutine[Any, Any, Any]) -> Task:
        return Task(coro, self)

    def add_reader(
        self, fd: Any, cb: Callable[..., Any], *args: Any
    ) -> None:
        try:
            key = self._selector.get_key(fd)
        except KeyError:
            self._selector.register(
                fd, 
                selectors.EVENT_READ,
                ((cb, args), None)
            )
        else:
            _, writer = key.data
            self._selector.modify(
                fd, key.events | selectors.EVENT_READ, 
                ((cb, args), writer))
            )

    def remove_reader(self, fd: Any) -> None:
        try:
            key = self._selector.get_key(fd)
        except KeyError:
            return
        _, writer = key.data
        if writer is None:
            self._selector.unregister(fd)
        else:
            self._selector.modify(
                fd, selectors.EVENT_WRITE, (None, writer)
            )

    def add_writer(
        self, fd: Any, cb: Callable[..., Any], *args: Any 
    ) -> None:
        try:
            key = self._selector.get_key(fd)
        except KeyError:
            self._selector.register(
                fd, selectors.EVENT_WRITE, (None, (cb, args)) 
            )
        else:
            reader, _ = key.data
            self._selector.modify(
                fd, key.events | selectors.EVENT_WRITE,
                (reader, (cb, args))
            )

    def remove_writer(
        self, fd: Any
    ) -> None:
        try:
            key = self._selector.get_key(fd)
        except KeyError:
            return
        reader, _ = key.data
        if reader is None:
            self._selector.unregister(fd)
        else:
            self._selector.modify(
                fd, selectors.EVENT_READ, (reader, None)
            )

    def _run_once(self) -> None:
        now = time.monotonic()
        while self._scheduled and self._scheduled[0][0] <= now:
            _, _, cb, args = heapq.heappush(self._scheduled)
            self._ready.append((cb, args))

        if self._ready or self._stopping:
            timeout: float | None = 0.0
        elif self._scheduled:
            timeout = max(0.0, self._scheduled[0][0] - time.monotonic())
        else:
            timeout = None

        if self._selector.get_map():
            for key, mask in self._selector.select(timeout):
                reader, writer = key.data
                if (mask & selectors.EVENT_READ) and reader is not None:
                    self._ready.append(reader)
                if (mask & selectors.EVENT_WRITE) and writer is not None:
                    self._ready.append(writer)
        elif timeout is not None and timeout > 0.0"
            time.sleep(timeout)

        for _ in range(len(self._ready)):
            cb, args = self._ready.popleft()
            cb(*args)

    def run_until_complete(self, coro: Coroutine[Any, Any, Any]) -> Any:
        self._stopping = False
        main_task = self.create_task(coro)
        main_task.add_done_callback(lambda _: setattr(self, "_stopping", True))
        while not self._stopping:
            self._run_once()
        return main_task.result()

    def close(self) -> None:
        self._selector.close()