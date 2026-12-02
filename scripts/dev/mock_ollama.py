"""Dev/test helper: fake Ollama embeddings (hashed bag of words) on :11500.

/api/embed is answered locally; every other call is proxied to a real Ollama (if any) so chat and
vision still use real models. Lets you test the full pipeline without pulling an embedding model.
Usage: python scripts/dev/mock_ollama.py [real_ollama_url]
"""

import hashlib
import json
import math
import re
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REAL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:11434"
DIM = 256


def vec(text: str) -> list[float]:
    v = [0.0] * DIM
    for w in re.findall(r"\w+", text.lower()):
        if w in ("search_document", "search_query"):
            continue
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % DIM] += 1.0 if (h >> 8) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Handler(BaseHTTPRequestHandler):
    def _send(self, data: bytes, ctype: str = "application/json", status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(data)

    def _proxy(self, body: bytes | None = None) -> None:
        req = urllib.request.Request(REAL + self.path, data=body, method=self.command,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                self.send_response(r.status)
                self.send_header("Content-Type", r.headers.get("Content-Type", "application/json"))
                self.end_headers()
                while chunk := r.read(1024):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except Exception as exc:  # no real Ollama available
            self._send(json.dumps({"error": str(exc)}).encode(), status=502)

    def do_GET(self) -> None:
        if self.path == "/api/tags":
            try:
                data = json.loads(urllib.request.urlopen(REAL + "/api/tags", timeout=5).read())
            except Exception:
                data = {"models": []}
            data["models"].append({"name": "mock-embed:latest"})
            self._send(json.dumps(data).encode())
            return
        self._proxy()

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/api/embed":
            data = json.loads(body)
            inp = data["input"] if isinstance(data["input"], list) else [data["input"]]
            self._send(json.dumps({"model": data["model"], "embeddings": [vec(t) for t in inp]}).encode())
            return
        self._proxy(body)

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 11500), Handler).serve_forever()
