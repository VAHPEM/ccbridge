# -*- coding: utf-8 -*-
"""No test talks to this Mac's real Ollama (port 11434): other projects measure with it, and a pause test would unload
their model. `tests/conftest.py` makes one `Guard` per test: it refuses the connection and the test fails at its end."""
import socket

PORT = 11434


class Guard:
    def __init__(self, monkeypatch):
        self.tried = []
        for name in ("connect", "connect_ex"):
            monkeypatch.setattr(socket.socket, name, self._wrap(getattr(socket.socket, name)))

    def _wrap(self, real):
        def connect(sock, addr):
            if isinstance(addr, tuple) and len(addr) > 1 and addr[1] == PORT:
                self.tried.append(addr[:2])
                raise ConnectionRefusedError(f"test: no connection to port {PORT} (the real Ollama)")
            return real(sock, addr)
        return connect
