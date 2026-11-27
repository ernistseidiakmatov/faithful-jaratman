#!/usr/bin/env python3
"""Static site + proposal API for Faithful · Жаратман.

Stdlib only. Run:  python3 server.py  (HOST, PORT, FAITHFUL_DATA, ADMIN_TOKEN env vars optional)

POST /api/proposals      one proposal as JSON -> appended to <data>/proposals.jsonl
GET  /api/proposals      all proposals (requires header  Authorization: Bearer $ADMIN_TOKEN)
"""
import hmac
import json
import os
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("FAITHFUL_DATA", ROOT / "data")).resolve()
STORE = DATA_DIR / "proposals.jsonl"
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
MAX_BODY = 64 * 1024
MAX_TEXT = 5000
# Never serve these over HTTP: stored data, server code, git metadata, dotfiles.
BLOCKED_PREFIXES = ("/data", "/server.py")

lock = threading.Lock()
seen_ids = set()


def load_ids():
    if STORE.exists():
        with STORE.open(encoding="utf-8") as f:
            for line in f:
                try:
                    seen_ids.add(json.loads(line)["id"])
                except (ValueError, KeyError, TypeError):
                    pass


def text(v, limit=MAX_TEXT):
    return isinstance(v, str) and len(v) <= limit


def validate(p):
    if not isinstance(p, dict):
        return "body must be a JSON object"
    if not text(p.get("id"), 64) or not p["id"]:
        return "id is required"
    if not text(p.get("episodeId"), 64):
        return "episodeId is required"
    if not isinstance(p.get("cueId"), (int, str)):
        return "cueId is required"
    proposed = p.get("proposed")
    if not isinstance(proposed, dict) or not all(text(proposed.get(k)) and proposed[k].strip() for k in ("ky", "ru")):
        return "proposed.ky and proposed.ru are required"
    if "reason" in p and not text(p["reason"]):
        return "reason too long"
    return None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def path_only(self):
        return self.path.split("?", 1)[0]

    def is_blocked(self):
        p = self.path_only()
        return p.startswith(BLOCKED_PREFIXES) or any(part.startswith(".") for part in p.split("/") if part)

    def do_GET(self):
        if self.path_only() == "/api/proposals":
            auth = self.headers.get("Authorization", "")
            if not ADMIN_TOKEN or not hmac.compare_digest(auth, "Bearer " + ADMIN_TOKEN):
                return self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            with lock:
                lines = STORE.read_text(encoding="utf-8").splitlines() if STORE.exists() else []
            return self.send_json(HTTPStatus.OK, {"proposals": [json.loads(l) for l in lines if l.strip()]})
        if self.is_blocked():
            return self.send_error(HTTPStatus.NOT_FOUND)
        super().do_GET()

    def do_HEAD(self):
        if self.is_blocked():
            return self.send_error(HTTPStatus.NOT_FOUND)
        super().do_HEAD()

    def do_POST(self):
        if self.path_only() != "/api/proposals":
            return self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_BODY:
            return self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body missing or too large"})
        try:
            proposal = json.loads(self.rfile.read(length))
        except ValueError:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
        error = validate(proposal)
        if error:
            return self.send_json(HTTPStatus.BAD_REQUEST, {"error": error})
        proposal["status"] = "pending"  # clients cannot self-approve
        proposal["receivedAt"] = datetime.now(timezone.utc).isoformat()
        with lock:
            if proposal["id"] in seen_ids:  # retries are idempotent
                return self.send_json(HTTPStatus.OK, {"id": proposal["id"], "duplicate": True})
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with STORE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(proposal, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            seen_ids.add(proposal["id"])
        self.send_json(HTTPStatus.CREATED, {"id": proposal["id"]})


if __name__ == "__main__":
    load_ids()
    host = os.environ.get("HOST", "")
    port = int(os.environ.get("PORT", "8000"))
    print(f"Serving {ROOT} on http://localhost:{port}  (proposals -> {STORE})")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
