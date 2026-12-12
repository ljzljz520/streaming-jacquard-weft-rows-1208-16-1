"""零依赖预览服务：HTTP 静态页 + JSON API + SSE 实时推送。

启动后浏览器打开 http://127.0.0.1:8000/ 即可看布面。服务本身只是
演示入口；所有状态语义都在 jacquard 包里，命令行/测试不经过 HTTP。
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from .store import FabricStore
from .renderer import Renderer, IncrementalCanvas
from .ingestor import DirectIngestor
from .parser import ProtocolError

_WEB_DIR = __file__.rsplit("/", 1)[0].rsplit("/", 1)[0] + "/web"


class PreviewServer:
    def __init__(self, store=None, host="127.0.0.1", port=8000):
        self.store = store or FabricStore()
        self.renderer = Renderer(self.store)
        self.ingestor = DirectIngestor(self.store)
        self._canvases = {}
        self.host = host
        self.port = port
        self._sse_clients = []
        self._sse_lock = threading.Lock()
        self.store.add_listener(self._broadcast)
        self._httpd = None

    def feed(self, chunk: bytes):
        self.ingestor.feed(chunk)

    def _broadcast(self, event):
        if event.get("type") == "doff":
            canvas = self._canvases.get(event["loom"])
            if canvas is not None:
                canvas.invalidate()
        payload = json.dumps(event, ensure_ascii=False)
        with self._sse_lock:
            dead = []
            for q in self._sse_clients:
                try:
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
            for q in dead:
                self._sse_clients.remove(q)

    def serve_forever(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send_json(self, obj, status=200):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)
                try:
                    if path == "/":
                        return self._static("index.html", "text/html; charset=utf-8")
                    if path == "/api/looms":
                        return self._send_json({"looms": server.store.looms()})
                    if path == "/api/render":
                        return self._render(qs)
                    if path == "/api/cell":
                        return self._cell(qs)
                    if path == "/api/usage":
                        return self._usage(qs)
                    if path == "/api/sheet":
                        return self._sheet(qs)
                    if path == "/api/events":
                        return self._sse()
                    self._send_json({"error": "not found"}, 404)
                except (KeyError, IndexError) as exc:
                    self._send_json({"error": str(exc)}, 404)
                except ProtocolError as exc:
                    self._send_json({"error": str(exc)}, 400)

            def do_POST(self):
                parsed = urlparse(self.path)
                if parsed.path != "/api/feed":
                    return self._send_json({"error": "not found"}, 404)
                length = int(self.headers.get("Content-Length", 0))
                data = self.rfile.read(length)
                try:
                    server.feed(data)
                except ProtocolError as exc:
                    return self._send_json({"error": str(exc)}, 400)
                self._send_json({"ok": True, "bytes": len(data)})

            def _static(self, name, content_type):
                with open(f"{_WEB_DIR}/{name}", "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _int(self, qs, name):
                return int(qs[name][0])

            def _render(self, qs):
                loom = self._int(qs, "loom")
                canvas = server._canvases.get(loom)
                if canvas is None:
                    canvas = IncrementalCanvas(server.store, server.renderer)
                    server._canvases[loom] = canvas
                img = canvas.paint(loom)
                # base64 传 RGBA，前端按 width 解码上屏。
                import base64

                self._send_json(
                    {
                        "width": img["width"],
                        "height": img["height"],
                        "draft_rows": img["draft_rows"],
                        "rgba": base64.b64encode(img["pixels"]).decode("ascii"),
                        "mask": base64.b64encode(img["draft_mask"]).decode("ascii"),
                    }
                )

            def _cell(self, qs):
                loom = self._int(qs, "loom")
                weft = self._int(qs, "weft")
                col = self._int(qs, "col")
                color_id, finalized = server.store.cell(loom, weft, col)
                self._send_json(
                    {
                        "loom": loom,
                        "weft": weft,
                        "col": col,
                        "color": color_id,
                        "finalized": finalized,
                    }
                )

            def _usage(self, qs):
                loom = self._int(qs, "loom")
                usage, total = server.renderer.color_usage(loom)
                draft = server.store.draft_snapshot(loom)
                self._send_json(
                    {
                        "usage": {str(k): v for k, v in sorted(usage.items())},
                        "finalized_cells": total,
                        "draft_cells": draft["filled"] if draft else 0,
                    }
                )

            def _sheet(self, qs):
                loom = self._int(qs, "loom")
                body = server.renderer.export_sheet(loom).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _sse(self):
                import queue as qmod

                q = qmod.Queue()
                with server._sse_lock:
                    server._sse_clients.append(q)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        payload = q.get()
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    with server._sse_lock:
                        if q in server._sse_clients:
                            server._sse_clients.remove(q)

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._httpd.serve_forever()

    def shutdown(self):
        if self._httpd:
            self._httpd.shutdown()
