"""Minimal stdlib Home Assistant websocket client (RFC 6455, text frames only).

Used by haact (Bob's own service calls, so the call's context id comes back deterministically) and
halisten (event-bus subscriber for the action log). ws:// and wss:// supported; no extensions.
"""
from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import struct
import time
from urllib.parse import urlparse


class WSError(Exception):
    pass


class Refused(WSError):
    """Home Assistant answered: no. Asking again another way gives a second attempt, not another answer."""


class Unanswered(WSError):
    """The command went out completely and no answer came: it may have been carried out."""


class HAWS:
    def __init__(self, url: str | None = None, token: str | None = None, timeout: float = 5.0):
        base = (url or os.environ.get("OMI_HASS_URL", "")).rstrip("/")
        if not base:
            raise WSError("OMI_HASS_URL unset")
        u = urlparse(base)
        self.secure = u.scheme in ("https", "wss")
        self.host = u.hostname or "localhost"
        self.port = u.port or (443 if self.secure else 80)
        self.path = (u.path.rstrip("/") or "") + "/api/websocket"
        self.token = token or os.environ.get("OMI_HASS_TOKEN", "")
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self._buf = b""
        self._id = 0
        self.ha_version = None

    # --- transport ---
    def connect(self) -> "HAWS":
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.secure:
            s = ssl.create_default_context().wrap_socket(s, server_hostname=self.host)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {self.path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = s.recv(4096)
            if not c:
                raise WSError("handshake closed")
            head += c
        head, self._buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise WSError(f"handshake: {head[:80]!r}")
        self.sock = s
        m = self.recv()
        if m.get("type") != "auth_required":
            raise WSError(f"unexpected {m}")
        self.send({"type": "auth", "access_token": self.token})
        m = self.recv()
        if m.get("type") != "auth_ok":
            raise WSError(f"auth failed: {m.get('message') or m.get('type')}")
        self.ha_version = m.get("ha_version")
        return self

    def close(self) -> None:
        try:
            if self.sock:
                self.sock.close()
        finally:
            self.sock = None

    def __enter__(self):
        return self.connect()

    def __exit__(self, *a):
        self.close()

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            c = self.sock.recv(65536)
            if not c:
                raise WSError("connection closed")
            self._buf += c
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _frame(self, op: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        hdr = bytes([0x80 | op])
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack("!Q", n)
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, obj: dict) -> None:
        self._frame(0x1, json.dumps(obj).encode())

    def recv(self) -> dict:
        data = b""
        while True:
            b0, b1 = self._read(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            p = self._read(n)
            if mask:
                p = bytes(b ^ mask[i % 4] for i, b in enumerate(p))
            if op == 0x8:
                raise WSError("server closed")
            if op == 0x9:
                self._frame(0xA, p)
                continue
            if op == 0xA:
                continue
            data += p
            if b0 & 0x80:
                return json.loads(data)

    # --- HA commands ---
    def command(self, msg: dict, timeout: float | None = None) -> dict:
        """Send a command with a fresh id and wait for its result (events for other ids are dropped)."""
        self._id += 1
        mid = self._id
        self.send({"id": mid, **msg})
        end = time.monotonic() + timeout if timeout else None
        while True:
            try:
                if end:  # for the answer as a whole: other events don't start the wait again
                    self.sock.settimeout(max(0.05, end - time.monotonic()))
                m = self.recv()
            except (OSError, WSError, ValueError) as e:
                raise Unanswered(f"{type(e).__name__}: {e}") from e
            if m.get("id") == mid and m.get("type") == "result":
                if not m.get("success"):
                    e = m.get("error") or {}
                    raise Refused(f"{e.get('code')}: {e.get('message')}")
                return m.get("result")

    def subscribe(self, event_type: str | None = None) -> int:
        self._id += 1
        mid = self._id
        msg = {"id": mid, "type": "subscribe_events"}
        if event_type:
            msg["event_type"] = event_type
        self.send(msg)
        while True:
            m = self.recv()
            if m.get("id") == mid and m.get("type") == "result":
                if not m.get("success"):
                    raise WSError(f"subscribe {event_type}: {m.get('error')}")
                return mid
