"""Takes your team from the Chrome extension, while the dashboard runs.

`./weekly ui` runs this module: a small HTTP server on 127.0.0.1 in the same
process as Streamlit, so the two start and stop together.

A request must name this address as its host, come from the extension in
`extension/`, and carry the key in `.fpl-receiver-key`. The team then goes
through `refresh_state.normalise` and `validate`, and is installed as a job, only
if it differs from the snapshot. If it does not, the snapshot's file time moves to
now, which is what every tool reads as its age.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [p for p in (ROOT, os.path.join(ROOT, "research")) if p not in sys.path]

import refresh_state as RS  # noqa: E402
from ui import jobs  # noqa: E402

KEY_FILE = os.path.join(ROOT, ".fpl-receiver-key")
RECEIVED = os.path.join(ROOT, jobs.RECEIVED)
MAX_BYTES = 64 * 1024           # a real team is about 3 KB

with open(os.path.join(ROOT, "extension", "manifest.json")) as _fh:
    MANIFEST = json.load(_fh)
PORT = urlsplit(MANIFEST["host_permissions"][0]).port


def _origin(public_key):
    """Chrome derives an extension's id from its public key: the first 16 bytes
    of the SHA-256, written with the letters a to p."""
    digest = hashlib.sha256(base64.b64decode(public_key)).hexdigest()[:32]
    return "chrome-extension://" + "".join(chr(ord("a") + int(c, 16)) for c in digest)


ORIGIN = _origin(MANIFEST["key"])


def load_key():
    """The private key, created on first use and readable only by you."""
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(KEY_FILE) as fh:
            key = fh.read().strip()
        if len(key) < 32:
            raise ValueError(f"{KEY_FILE} is damaged. Delete it and start again.")
        return key
    key = secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as fh:
        fh.write(key)
    return key


# ------------------------------------------------------------------- the team
class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


_one_at_a_time = threading.Lock()


def _same(snap):
    """Is this the installed team? The time it was captured does not count."""
    try:
        with open(RS.SNAPSHOT) as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        return False
    return ({k: v for k, v in old.items() if k != "_captured"}
            == {k: v for k, v in snap.items() if k != "_captured"})


def receive(payload):
    """Install a team if it changed. Returns (HTTP status, message), or raises Refused."""
    if not isinstance(payload, dict) or payload.get("entry") != RS.ENTRY:
        raise Refused(422, "This is not the team in .fpl.json")
    raw = payload.get("team")
    try:
        snap = RS.normalise(raw)
        problems = RS.validate(snap)
    except (AttributeError, KeyError, TypeError, ValueError):
        problems = ["not a my-team payload"]
    if problems:
        raise Refused(422, "FPL sent an unexpected team: " + "; ".join(problems))
    with _one_at_a_time:
        now = jobs.current()
        if now and now["command"] == "received":
            return 202, "Sent. The dashboard is already installing your team"
        if now:
            raise Refused(409, f"{now['label']} is running. Reload the FPL page when it ends")
        if _same(snap):
            os.utime(RS.SNAPSHOT)
            return 200, "Your team has not changed"
        os.makedirs(os.path.dirname(RECEIVED), exist_ok=True)
        with open(RECEIVED, "w") as fh:
            json.dump(raw, fh)
        try:
            jobs.start("received")
        except jobs.Busy as e:
            raise Refused(409, "Another job is running. "
                               "Reload the FPL page when it ends") from e
        return 202, "Sent. Your team changed, so the dashboard will update shortly"


# ----------------------------------------------------------------- the server
class Handler(BaseHTTPRequestHandler):
    timeout = 10                # seconds a slow sender may hold a connection

    def _body(self):
        size = self.headers.get("Content-Length") or ""
        if not (size.isascii() and size.isdigit()):
            raise Refused(411, "The request must give its size")
        if len(size) > 9 or int(size) > MAX_BYTES:
            raise Refused(413, "The request is too large")
        return self.rfile.read(int(size))

    def _answer(self):
        # Read first: closing with data unread can hide the reply from the sender.
        body = self._body()
        if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
            raise Refused(403, "Unexpected host")
        if self.headers.get_all("Origin") != [ORIGIN]:
            raise Refused(403, "Unexpected origin")
        sent = (self.headers.get("X-FPL-Key") or "").encode()
        if not hmac.compare_digest(sent, self.server.key.encode()):
            raise Refused(401, "The key is wrong. Click this icon to paste it again")
        if self.path == "/check":
            return 200, "The dashboard is connected"
        if self.path != "/team":
            raise Refused(404, "Unknown address")
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise Refused(400, "The request is not JSON") from None
        return receive(payload)

    def do_POST(self):
        try:
            status, message = self._answer()
        except Refused as e:
            status, message = e.status, e.message
        except TimeoutError:
            self.close_connection = True
            return
        except Exception as e:  # noqa: BLE001  (say so, rather than drop the connection)
            print(f"receiver: {type(e).__name__}: {e}", file=sys.stderr)
            status, message = 500, "The dashboard could not save your team"
        reply = json.dumps({"message": message}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass                    # requests carry your team: keep them out of the terminal


def serve(port=PORT):
    """Start the receiver in the background and return its server."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.key = load_key()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(args):
    try:
        serve()
    except (OSError, ValueError) as e:
        print(f"The Chrome extension cannot reach this dashboard: {e}\n"
              "Everything else works. Is another dashboard already open?", file=sys.stderr)
    from streamlit.web import cli
    sys.argv = ["streamlit", "run", os.path.join(ROOT, "ui", "app.py"), *args]
    return cli.main()


if __name__ == "__main__":
    from ui import receiver     # Streamlit replaces __main__, so do not run from it
    sys.exit(receiver.main(sys.argv[1:]))
