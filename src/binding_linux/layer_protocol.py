"""Line protocol between the daemon and the OpenXR layer.

The layer is a small C library, so the protocol is deliberately simple:
tab-separated fields, one message per line, strings URL-encoded.

Layer -> daemon:
    HELLO\\t<version>\\t<pid>\\t<app>\\t<exe>
    ACTION\\t<handle hex>\\t<type>\\t<set>\\t<name>\\t<localized>\\t<subactions>
    PONG

Daemon -> layer:
    SET\\t<handle hex>\\t<b>\\t<0|1>\\t<subaction>
    SET\\t<handle hex>\\t<f>\\t<value>\\t<subaction>
    SET\\t<handle hex>\\t<v>\\t<x>\\t<y>\\t<subaction>
    CLEAR\\t<handle hex>\\t<subaction>
    PING
"""

from __future__ import annotations

from urllib.parse import quote, unquote

__all__ = [
    "encode_field",
    "decode_field",
    "split_line",
    "set_bool",
    "set_float",
    "set_vector2",
    "clear",
]


def encode_field(value: str) -> str:
    return quote(value, safe="")


def decode_field(value: str) -> str:
    return unquote(value)


def split_line(line: str) -> list[str]:
    return line.rstrip("\r\n").split("\t")


def set_bool(handle: int, value: bool, subaction: str = "any") -> str:
    return f"SET\t{handle:x}\tb\t{1 if value else 0}\t{subaction}\n"


def set_float(handle: int, value: float, subaction: str = "any") -> str:
    return f"SET\t{handle:x}\tf\t{value:.9g}\t{subaction}\n"


def set_vector2(
    handle: int, x: float, y: float, subaction: str = "any"
) -> str:
    return f"SET\t{handle:x}\tv\t{x:.9g}\t{y:.9g}\t{subaction}\n"


def clear(handle: int, subaction: str = "any") -> str:
    return f"CLEAR\t{handle:x}\t{subaction}\n"
