"""Localhost bridge for the Vest web session token.

Vest tokens live only in the Vest page's memory, so a userscript posts the
current JWT here and the connector reads it through ``TokenSource``. The
server binds loopback only, requires a shared key, never logs or echoes the
token, and keeps it in memory.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .client import VestError

_MAX_BODY = 8192


def is_user_token(token: str) -> bool:
    """A Vest user JWT: userId present, no accountId, unexpired. Signature not checked."""
    parts = token.split(".")
    if len(parts) != 3:
        return False
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, TypeError, binascii.Error):
        return False
    if not isinstance(claims, dict):
        return False
    if claims.get("userId") in (None, ""):
        return False
    if claims.get("accountId") is not None:
        return False
    exp = claims.get("exp")
    return isinstance(exp, (int, float)) and exp * 1000 > time.time() * 1000


class TokenBridge:
    """Loopback HTTP receiver implementing ``TokenSource``."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 8765, key: str | None = None) -> None:
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("bridge must bind loopback")
        self.key = key or secrets.token_urlsafe(24)
        self._token = ""
        self._lock = threading.Lock()
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/token":
                    self._reply(404, {"error": "not found"})
                    return
                if self.headers.get("X-Bridge-Key") != bridge.key:
                    self._reply(403, {"error": "bad key"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > _MAX_BODY:
                    self._reply(400, {"error": "bad body"})
                    return
                try:
                    payload = json.loads(self.rfile.read(length))
                except (ValueError, UnicodeDecodeError):
                    self._reply(400, {"error": "bad json"})
                    return
                token = payload.get("token") if isinstance(payload, dict) else None
                if not isinstance(token, str) or not token.strip():
                    self._reply(400, {"error": "token required"})
                    return
                if not is_user_token(token.strip()):
                    self._reply(400, {"error": "user token required"})
                    return
                bridge.set_token(token.strip())
                self._reply(200, {"ok": True})

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._reply(200, {"ok": True, "has_token": bridge.has_token()})
                else:
                    self._reply(404, {"error": "not found"})

            def log_message(self, format: str, *args: object) -> None:
                """Never log request lines; they may carry credentials."""

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def start(self) -> TokenBridge:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def set_token(self, token: str) -> None:
        with self._lock:
            self._token = token

    def has_token(self) -> bool:
        with self._lock:
            return bool(self._token) and is_user_token(self._token)

    def user_token(self) -> str:
        with self._lock:
            token = self._token
        if not token or not is_user_token(token):
            raise VestError("bridge has no unexpired Vest token yet; open the Vest tab")
        return token


def main() -> None:
    parser = argparse.ArgumentParser(description="Vest token bridge")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    bridge = TokenBridge(port=args.port).start()
    print(f"bridge port: {bridge.port}")
    print(f"bridge key:  {bridge.key}")
    print("paste both into connectors/vest/bridge.user.js, then open the Vest tab")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        bridge.stop()


if __name__ == "__main__":
    main()
