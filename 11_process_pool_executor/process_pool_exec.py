from itertools import count
from multiprocessing import Queue, Process
from concurrent.futures import Future, ProcessPoolExecutor
from typing import Callable, Any
from threading import Lock, Thread
import time


JobID = int


def consumer(ready_queue: Queue, results_queue: Queue) -> None:
    while True:
        job = ready_queue.get()
        if job is None:
            return

        job_id, fn, args, kwargs = job
        try:
            results_queue.put((job_id, True, fn(*args, **kwargs)))
        except Exception as exc:
            results_queue.put((job_id, False, exc))


class MyProcessPoolExecutor:
    def __init__(self, n_workers: int):
        self.ready_queue: Queue = Queue()
        self.results_queue: Queue = Queue()
        self.futures_map: dict[JobID, Future] = {}
        self.cur_job_id = count()
        self.lock = Lock()
        self.shut_down = False
        self.workers = [
            Process(target=consumer, args=(self.ready_queue, self.results_queue))
            for _ in range(n_workers)
        ]
        for w in self.workers:
            w.start()
        self.collector = Thread(target=self.collect, daemon=True)
        self.collector.start()

    def submit(
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> Future:
        with self.lock:
            if self.shut_down:
                raise RuntimeError("cannot submit after shutdown")
            job_id = next(self.cur_job_id)
            future = Future()
            self.futures_map[job_id] = future
            self.ready_queue.put((job_id, fn, args, kwargs))
        return future

    def collect(self) -> None:
        while True:
            job = self.results_queue.get()
            if job is None:
                return
            job_id, ok, result = job
            with self.lock:
                future = self.futures_map.pop(job_id)
            if ok:
                future.set_result(result)
            else:
                future.set_exception(result)

    def shutdown(self) -> None:
        with self.lock:
            self.shut_down = True
            for _ in self.workers:
                self.ready_queue.put(None)
        for w in self.workers:
            w.join()
        self.results_queue.put(None)
        self.collector.join()


def fib(n: int) -> int:
    return n if n < 2 else fib(n - 1) + fib(n - 2)


def run_benchmark(tasks: list[int], n_workers: int = 4) -> None:
    # 1. Sequential baseline
    t0 = time.perf_counter()
    seq_results = [fib(n) for n in tasks]
    seq_total = time.perf_counter() - t0

    # 2. MyProcessPoolExecutor
    t0 = time.perf_counter()
    my_pool = MyProcessPoolExecutor(n_workers=n_workers)
    t_init = time.perf_counter()

    futures = [my_pool.submit(fib, n) for n in tasks]
    my_results = [f.result() for f in futures]
    t_exec = time.perf_counter()

    my_pool.shutdown()
    t_end = time.perf_counter()

    my_startup = t_init - t0
    my_work = t_exec - t_init
    my_shutdown = t_end - t_exec
    my_total = t_end - t0

    # 3. Standard library ProcessPoolExecutor
    t0 = time.perf_counter()
    std_pool = ProcessPoolExecutor(max_workers=n_workers)
    t_init = time.perf_counter()

    std_futures = [std_pool.submit(fib, n) for n in tasks]
    std_results = [f.result() for f in std_futures]
    t_exec = time.perf_counter()

    std_pool.shutdown()
    t_end = time.perf_counter()

    std_startup = t_init - t0
    std_work = t_exec - t_init
    std_shutdown = t_end - t_exec
    std_total = t_end - t0

    assert seq_results == my_results == std_results, "Result mismatch!"

    print(f"Tasks: fib({tasks[0]}..{tasks[-1]}) | Workers: {n_workers}\n")
    print(f"{'Executor':<24} {'Startup':>9} {'Compute':>9} {'Shutdown':>9} {'Total':>9} {'Speedup':>9}")
    print("-" * 73)
    print(f"{'Sequential':<24} {'-':>9} {seq_total:>8.3f}s {'-':>9} {seq_total:>8.3f}s {'1.00x':>9}")
    print(
        f"{'MyProcessPoolExecutor':<24} {my_startup:>8.3f}s {my_work:>8.3f}s "
        f"{my_shutdown:>8.3f}s {my_total:>8.3f}s {seq_total / my_total:>8.2f}x"
    )
    print(
        f"{'stdlib ProcessPool':<24} {std_startup:>8.3f}s {std_work:>8.3f}s "
        f"{std_shutdown:>8.3f}s {std_total:>8.3f}s {seq_total / std_total:>8.2f}x"
    )


if __name__ == "__main__":
    run_benchmark(tasks=list(range(30, 38)), n_workers=4)