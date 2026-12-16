"""Serveur HTTP du Loup-Garou (bibliothèque standard uniquement).

Lancement :  python3 server.py [--port 8000]
"""
import argparse
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agents.llm import LLMError, list_models
from game.engine import DEFAULT_CONFIG, NOMS, Game

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(ROOT, "config.json")
SESSIONS = {}


def load_defaults():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


class Session:
    def __init__(self, config):
        self.id = uuid.uuid4().hex[:8]
        self.events = []
        self.cond = threading.Condition()
        self.done = False
        self.game = Game(config, self.emit)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        self.game.run()
        with self.cond:
            self.done = True
            self.cond.notify_all()

    def emit(self, event):
        with self.cond:
            event["seq"] = len(self.events)
            self.events.append(event)
            self.cond.notify_all()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # journal plus discret
        if "/stream" not in self.path:
            super().log_message(fmt, *args)

    def _json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _session(self, parts):
        s = SESSIONS.get(parts[2]) if len(parts) > 2 else None
        if not s:
            self._json({"error": "partie introuvable"}, 404)
        return s

    def do_GET(self):
        path = self.path.split("?")[0]
        parts = path.strip("/").split("/")
        if path in ("/", "/index.html"):
            with open(os.path.join(ROOT, "static", "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/config":
            self._json({"defaults": load_defaults(), "noms": NOMS})
        elif path == "/api/models":
            try:
                self._json({"models": list_models(load_defaults()["ollama_url"])})
            except LLMError as e:
                self._json({"error": str(e), "models": []}, 502)
        elif len(parts) == 4 and parts[:2] == ["api", "game"] and parts[3] == "stream":
            s = self._session(parts)
            if s:
                self._stream(s)
        else:
            self._json({"error": "introuvable"}, 404)

    def do_POST(self):
        parts = self.path.strip("/").split("/")
        if parts == ["api", "game"]:
            try:
                s = Session(self._body())
            except (ValueError, TypeError) as e:
                return self._json({"error": "configuration invalide : %s" % e}, 400)
            SESSIONS[s.id] = s
            self._json({"id": s.id, "config": s.game.cfg})
        elif len(parts) == 4 and parts[:2] == ["api", "game"] and parts[3] in ("pause", "resume", "stop"):
            s = self._session(parts)
            if s:
                getattr(s.game, parts[3])()
                self._json({"ok": True})
        else:
            self._json({"error": "introuvable"}, 404)

    def _stream(self, s):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        last = self.headers.get("Last-Event-ID")
        idx = int(last) + 1 if last and last.isdigit() else 0
        try:
            while True:
                with s.cond:
                    s.cond.wait_for(lambda: len(s.events) > idx or s.done, timeout=15)
                    batch = s.events[idx:]
                    finished = s.done
                if batch:
                    out = "".join("id: %d\ndata: %s\n\n" % (e["seq"], json.dumps(e, ensure_ascii=False))
                                  for e in batch)
                    self.wfile.write(out.encode("utf-8"))
                    idx += len(batch)
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                if finished and idx >= len(s.events):
                    break
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print("🐺 Loup-Garou : http://%s:%d" % (a.host, a.port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
