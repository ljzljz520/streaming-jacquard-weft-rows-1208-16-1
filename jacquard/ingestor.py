"""数据接入：把一段段字节流喂给解析器。

Ingestor 为每个机台维护独立队列与工作线程，两台机器并行收流、互不
阻塞；同机台的字节块严格按入队顺序消费，因此机台内部字节序列不变。
DirectIngestor 是同步直连，测试与单线程场景用它，两条路径语义一致。
"""

import queue
import threading

from .parser import StreamingParser, ProtocolError


class DirectIngestor:
    def __init__(self, sink):
        self.parser = StreamingParser(sink)

    def feed(self, chunk: bytes) -> None:
        self.parser.feed(chunk)

    def close(self) -> None:
        pass


class _LoomWorker:
    def __init__(self, loom_id, sink):
        self.loom_id = loom_id
        self.queue = queue.Queue()
        self.parser = StreamingParser(sink)
        self.error = None
        self.thread = threading.Thread(
            target=self._run, name=f"jacquard-loom-{loom_id}", daemon=True
        )
        self.thread.start()

    def _run(self):
        q = self.queue
        try:
            while True:
                chunk = q.get()
                if chunk is None:
                    return
                self.parser.feed(chunk)
        except ProtocolError as exc:
            self.error = exc


class Ingestor:
    """按机台分流的并行接入器。

    每块数据只属于一台机器；路由在调用方按机台连接完成，块内部保持
    原始字节边界，解析器仍可在任意字节处续传。
    """

    def __init__(self, sink):
        self._sink = sink
        self._workers = {}
        self._guard = threading.Lock()

    def _worker_for(self, loom_id):
        worker = self._workers.get(loom_id)
        if worker is None:
            with self._guard:
                worker = self._workers.get(loom_id)
                if worker is None:
                    worker = _LoomWorker(loom_id, self._sink)
                    self._workers[loom_id] = worker
        return worker

    def feed(self, loom_id: int, chunk: bytes) -> None:
        if not chunk:
            return
        self._worker_for(loom_id).queue.put(bytes(chunk))

    def close(self, timeout=None) -> None:
        """等待所有机台的在途数据解析完，并抛出首个协议错误。"""
        first_error = None
        for worker in self._workers.values():
            worker.queue.put(None)
        for worker in self._workers.values():
            worker.thread.join(timeout)
            if worker.thread.is_alive():
                raise TimeoutError(f"机台 {worker.loom_id} 关闭超时")
            if worker.error is not None and first_error is None:
                first_error = worker.error
        self._workers.clear()
        if first_error is not None:
            raise first_error
