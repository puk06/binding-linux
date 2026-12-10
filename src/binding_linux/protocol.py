"""JSON-lines protocol used between the CLI and the daemon."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

__all__ = ["RequestError", "request"]

_MAX_LINE = 4 * 1024 * 1024


class RequestError(RuntimeError):
    """Raised when the daemon returns an error or an invalid response."""


def _encode_request(data: dict[str, Any]) -> bytes:
    return (
        json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def request(
    socket_path: Path,
    data: dict[str, Any],
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send one request to the daemon and return its response."""

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(str(socket_path))
        except OSError as exc:
            raise RequestError(
                f"daemon is not running (or socket {socket_path} is unavailable): {exc}"
            ) from exc

        sock.sendall(_encode_request(data))

        chunks = bytearray()
        while b"\n" not in chunks and len(chunks) <= _MAX_LINE:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks += chunk

    if not chunks:
        raise RequestError("daemon closed the connection without a response")
    if len(chunks) > _MAX_LINE:
        raise RequestError("daemon response is too large")

    line = bytes(chunks).split(b"\n", 1)[0]
    try:
        response = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RequestError(f"invalid response from daemon: {exc}") from exc

    if not isinstance(response, dict):
        raise RequestError("invalid response from daemon: expected an object")
    return response
