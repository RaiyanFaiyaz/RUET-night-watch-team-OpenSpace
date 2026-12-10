"""Multi-threaded HTTP/1.1 server for Night Watch."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from .engine import NightWatchEngine


class NightWatchHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, server_address: tuple[str, int], engine: Optional[NightWatchEngine] = None) -> None:
        self.engine = engine or NightWatchEngine()
        super().__init__(server_address, NightWatchRequestHandler)


class NightWatchRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress default noisy stderr logging per request for burst throughput
        return

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes:
        te = self.headers.get("Transfer-Encoding", "").lower()
        if "chunked" in te:
            chunks: list[bytes] = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                size_str = line.split(b";", 1)[0].strip()
                size = int(size_str, 16)
                if size == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)

        cl = self.headers.get("Content-Length")
        if cl is None:
            return b""
        length = int(cl)
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(404, {"error": "NOT_FOUND"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path != "/decide":
            self._send_json(404, {"error": "NOT_FOUND"})
            return

        raw_body = self._read_body()
        engine: NightWatchEngine = self.server.engine  # type: ignore[attr-defined]
        try:
            status, body = engine.decide_raw(raw_body)
        except Exception:
            status, body = 500, {"error": "INTERNAL_ERROR"}
        self._send_json(status, body)


def create_server(host: str = "0.0.0.0", port: int = 8080) -> NightWatchHTTPServer:
    return NightWatchHTTPServer((host, port), NightWatchEngine())


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = create_server(host=host, port=port)
    print(f"Night Watch listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
