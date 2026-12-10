"""The persistent binding-linux daemon."""

from __future__ import annotations

import heapq
import json
import logging
import os
import selectors
import signal
import socket
import stat
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import layer_protocol, vrchat
from .actions import Action, ActionIndex, check_value, normalize
from .config import AppConfig, Config, ConfigError, CommandConfig, load_config

__all__ = ["Daemon"]

log = logging.getLogger("binding_linux.daemon")

_MAX_LINE = 4 * 1024 * 1024
_MAX_LAYER_LINE = 64 * 1024


@dataclass
class Resolved:
    layer: "LayerConnection"
    action: Action
    kind: str
    value: Any = None
    hand: str = "any"
    ms: int | None = None


class LayerConnection:
    """One game process connected through the OpenXR layer."""

    def __init__(self, daemon: "Daemon", sock: socket.socket):
        self.daemon = daemon
        self.sock = sock
        self.sock.setblocking(False)
        self.pid: int | None = None
        self.app = "unknown"
        self.exe = ""
        self.index = ActionIndex()
        self.buffer = bytearray()
        self.outbuf = bytearray()
        self.closed = False
        self.connected_at = time.monotonic()

    def send(self, line: str) -> None:
        if self.closed:
            return
        self.outbuf.extend(line.encode("utf-8"))
        self.flush()

    def flush(self) -> None:
        if self.closed:
            return
        while self.outbuf:
            try:
                n = self.sock.send(self.outbuf)
            except BlockingIOError:
                break
            except OSError as exc:
                log.debug("layer %s send failed: %s", self.app, exc)
                self.close()
                return
            if n <= 0:
                break
            del self.outbuf[:n]

        if self.closed:
            return
        try:
            if self.outbuf:
                self.daemon.selector.modify(
                    self.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, self
                )
            else:
                self.daemon.selector.modify(self.sock, selectors.EVENT_READ, self)
        except (KeyError, ValueError, OSError):
            pass

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.daemon.selector.unregister(self.sock)
        except (KeyError, ValueError, OSError):
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        self.daemon.layers = [x for x in self.daemon.layers if x is not self]
        for key in list(self.daemon._toggle_state):
            if key[0] == self.app:
                del self.daemon._toggle_state[key]
        log.info("layer disconnected: %s (pid %s)", self.app, self.pid)


class Daemon:
    def __init__(
        self,
        config_path: Path,
        *,
        socket_path: Path | None = None,
        layer_socket: str | None = None,
    ):
        self.config = load_config(config_path)
        if socket_path is not None:
            self.config.socket_path = Path(socket_path)
        if layer_socket is not None:
            self.config.layer_socket = layer_socket

        self.selector = selectors.DefaultSelector()
        self.cli_sock: socket.socket | None = None
        self.layer_sock: socket.socket | None = None
        self.layers: list[LayerConnection] = []
        self._timers: list[tuple[float, int, Callable[[], None]]] = []
        self._timer_seq = 0
        self._toggle_state: dict[tuple[str, int, str], bool] = {}
        self.running = False
        self.reload_requested = False
        self._cli_bound = False

        try:
            self._open_cli_socket()
            self._open_layer_socket()
        except Exception:
            self._close_servers()
            raise

    # ------------------------------------------------------------------
    # Socket setup
    # ------------------------------------------------------------------

    def _open_cli_socket(self) -> None:
        path = self.config.socket_path
        path.parent.mkdir(parents=True, exist_ok=True)

        if path.exists() or path.is_symlink():
            try:
                mode = path.stat().st_mode
            except OSError as exc:
                raise RuntimeError(f"could not stat {path}: {exc}") from exc
            if not stat.S_ISSOCK(mode):
                raise RuntimeError(
                    f"{path} exists but is not a Unix socket; refusing to remove it"
                )
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.25)
            try:
                probe.connect(str(path))
            except OSError:
                try:
                    path.unlink()
                except OSError as exc:
                    raise RuntimeError(
                        f"could not remove stale socket {path}: {exc}"
                    ) from exc
            else:
                raise RuntimeError(
                    f"another binding-linux daemon is already listening on {path}"
                )
            finally:
                probe.close()

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(path))
        os.chmod(path, 0o600)
        sock.listen(16)
        sock.setblocking(False)
        self.cli_sock = sock
        self._cli_bound = True
        self.selector.register(sock, selectors.EVENT_READ, "cli")

    def _open_layer_socket(self) -> None:
        name = self.config.layer_socket
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if name.startswith("/"):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            sock.bind(str(path))
            os.chmod(path, 0o600)
        else:
            sock.bind("\0" + name)
        sock.listen(16)
        sock.setblocking(False)
        self.layer_sock = sock
        self.selector.register(sock, selectors.EVENT_READ, "layer")

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    def run(self) -> None:
        self._install_signal_handlers()
        self.running = True
        self._log_startup()

        try:
            while self.running:
                if self.reload_requested:
                    self.reload_requested = False
                    try:
                        self.reload()
                    except Exception as exc:
                        log.error("reload failed: %s", exc)

                timeout = 0.5
                if self._timers:
                    timeout = max(0.0, self._timers[0][0] - time.monotonic())

                try:
                    events = self.selector.select(timeout)
                except InterruptedError:
                    continue

                for key, mask in events:
                    data = key.data
                    if data == "cli":
                        self._accept_cli()
                    elif data == "layer":
                        self._accept_layer()
                    elif isinstance(data, LayerConnection):
                        if mask & selectors.EVENT_READ:
                            self._read_layer(data)
                        if mask & selectors.EVENT_WRITE:
                            data.flush()

                self._run_timers()
        finally:
            self.close()

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            # Tests and embedders may run the daemon in a worker thread.
            return

        def on_term(signum: int, _frame: Any) -> None:
            log.info("received signal %d, shutting down", signum)
            self.running = False

        def on_hup(_signum: int, _frame: Any) -> None:
            log.info("received SIGHUP, reloading config")
            self.reload_requested = True

        signal.signal(signal.SIGINT, on_term)
        signal.signal(signal.SIGTERM, on_term)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, on_hup)

    def _log_startup(self) -> None:
        log.info("binding-linux daemon starting")
        log.info("  config:      %s", self.config.path)
        log.info("  CLI socket:  %s", self.config.socket_path)
        log.info("  layer socket: %s", self.config.layer_socket)
        log.info("  pulse:       %d ms", self.config.pulse_ms)
        log.info("  apps:        %d configured", len(self.config.apps))

    # ------------------------------------------------------------------
    # Timers
    # ------------------------------------------------------------------

    def _schedule(self, delay: float, callback: Callable[[], None]) -> None:
        self._timer_seq += 1
        heapq.heappush(
            self._timers,
            (time.monotonic() + max(0.0, delay), self._timer_seq, callback),
        )

    def _run_timers(self) -> None:
        now = time.monotonic()
        while self._timers and self._timers[0][0] <= now:
            _, _, callback = heapq.heappop(self._timers)
            try:
                callback()
            except Exception:
                log.exception("timer callback failed")

    # ------------------------------------------------------------------
    # CLI
    # ------------------------------------------------------------------

    def _accept_cli(self) -> None:
        assert self.cli_sock is not None
        try:
            conn, _ = self.cli_sock.accept()
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            log.warning("CLI accept failed: %s", exc)
            return

        conn.settimeout(5.0)
        with conn:
            try:
                raw = self._read_cli_line(conn)
                if not raw:
                    return
                try:
                    req = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    response = {"ok": False, "error": f"invalid request: {exc}"}
                else:
                    if not isinstance(req, dict):
                        response = {
                            "ok": False,
                            "error": "invalid request: expected an object",
                        }
                    else:
                        response = self._handle_request(req)
            except (OSError, socket.timeout) as exc:
                response = {"ok": False, "error": f"client I/O error: {exc}"}
            except Exception as exc:
                log.exception("CLI request failed")
                response = {"ok": False, "error": str(exc)}

            try:
                payload = (
                    json.dumps(response, ensure_ascii=False, separators=(",", ":"))
                    + "\n"
                ).encode("utf-8")
                conn.sendall(payload)
            except OSError:
                pass

    @staticmethod
    def _read_cli_line(conn: socket.socket) -> bytes:
        chunks = bytearray()
        while b"\n" not in chunks and len(chunks) <= _MAX_LINE:
            chunk = conn.recv(65536)
            if not chunk:
                break
            chunks += chunk
        if len(chunks) > _MAX_LINE:
            raise ValueError("request too large")
        return bytes(chunks).split(b"\n", 1)[0]

    def _handle_request(self, req: dict[str, Any]) -> dict[str, Any]:
        op = req.get("op")

        if op in ("ping", "status"):
            return self._status()

        if op == "trigger":
            spec = req.get("spec")
            if not isinstance(spec, str) or not spec:
                return {"ok": False, "error": "trigger: 'spec' must be a non-empty string"}
            return self._handle_trigger(req)

        if op == "list":
            return self._list(req.get("app"))

        if op == "reload":
            self.reload()
            return {"ok": True, "apps": len(self.config.apps)}

        if op == "shutdown":
            self.running = False
            return {"ok": True}

        return {"ok": False, "error": f"unknown operation: {op!r}"}

    # ------------------------------------------------------------------
    # Layer connections
    # ------------------------------------------------------------------

    def _accept_layer(self) -> None:
        assert self.layer_sock is not None
        try:
            conn, _ = self.layer_sock.accept()
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            log.warning("layer accept failed: %s", exc)
            return

        uid = self._peer_uid(conn)
        if uid is not None and uid != os.getuid():
            log.warning("rejecting layer connection from uid %d", uid)
            conn.close()
            return

        layer = LayerConnection(self, conn)
        self.layers.append(layer)
        self.selector.register(conn, selectors.EVENT_READ, layer)
        log.info("layer connected (waiting for HELLO)")

    @staticmethod
    def _peer_uid(sock: socket.socket) -> int | None:
        try:
            creds = sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            _pid, uid, _gid = struct.unpack("3i", creds)
            return uid
        except OSError:
            return None

    def _read_layer(self, layer: LayerConnection) -> None:
        try:
            data = layer.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError as exc:
            log.debug("layer recv failed: %s", exc)
            layer.close()
            return

        if not data:
            layer.close()
            return

        layer.buffer.extend(data)
        while True:
            idx = layer.buffer.find(b"\n")
            if idx < 0:
                break
            line = bytes(layer.buffer[:idx]).decode("utf-8", "replace")
            del layer.buffer[: idx + 1]
            if len(line) > _MAX_LAYER_LINE:
                log.warning("oversized line from layer %s", layer.app)
                layer.close()
                return
            self._handle_layer_line(layer, line)

        if len(layer.buffer) > _MAX_LAYER_LINE:
            log.warning("layer %s sent an oversized buffer", layer.app)
            layer.close()

    def _handle_layer_line(self, layer: LayerConnection, line: str) -> None:
        fields = layer_protocol.split_line(line)
        if not fields or not fields[0]:
            return

        op = fields[0]

        if op == "HELLO":
            if len(fields) < 5:
                log.warning("malformed HELLO from layer")
                return
            try:
                pid = int(fields[2])
            except ValueError:
                pid = None
            layer.pid = pid
            layer.app = layer_protocol.decode_field(fields[3])
            layer.exe = layer_protocol.decode_field(fields[4])
            layer.index = ActionIndex()
            log.info(
                "layer registered: %s (pid %s) exe=%s",
                layer.app,
                layer.pid,
                layer.exe,
            )
            return

        if op == "ACTION":
            if len(fields) < 7:
                log.debug("malformed ACTION line")
                return
            try:
                handle = int(fields[1], 16)
            except ValueError:
                return
            action_type = fields[2]
            set_name = layer_protocol.decode_field(fields[3])
            name = layer_protocol.decode_field(fields[4])
            localized = layer_protocol.decode_field(fields[5])
            sub_raw = fields[6]
            subactions = [
                layer_protocol.decode_field(x)
                for x in sub_raw.split(",")
                if x
            ]
            action = Action(
                handle=handle,
                type=action_type,
                set=set_name,
                name=name,
                localized=localized,
                subactions=subactions,
            )
            layer.index.add(action)
            log.debug(
                "action %s/%s (%s) handle=%x subactions=%s",
                set_name,
                name,
                action.type_name,
                handle,
                subactions,
            )
            return

        if op == "PONG":
            return

        log.debug("unknown layer message: %s", op)

    # ------------------------------------------------------------------
    # Trigger resolution
    # ------------------------------------------------------------------

    def _handle_trigger(self, req: dict[str, Any]) -> dict[str, Any]:
        spec = req["spec"]
        if ":" in spec:
            app_name, command = spec.split(":", 1)
        else:
            if not self.config.default_app:
                return {
                    "ok": False,
                    "error": (
                        "command must be written as 'Application:Command' "
                        "(or set daemon.default_app)"
                    ),
                }
            app_name, command = self.config.default_app, spec

        app_name = app_name.strip()
        command = command.strip()
        if not app_name or not command:
            return {"ok": False, "error": "empty application or command"}

        layer = self._find_layer(app_name, req.get("pid"))
        if layer is None:
            connected = sorted({x.app for x in self.layers if x.pid is not None})
            hint = ", ".join(connected) if connected else "none"
            return {
                "ok": False,
                "error": (
                    f"{app_name!r} is not connected through the OpenXR layer "
                    f"(connected: {hint}). Is the game running and the layer installed?"
                ),
            }

        app_config = self._app_config(app_name, layer.app)
        resolved = self._resolve(layer, app_config, command)
        if isinstance(resolved, str):
            return {"ok": False, "error": resolved}

        kind_override = req.get("kind")
        if kind_override is not None:
            if not isinstance(kind_override, str):
                return {"ok": False, "error": "'kind' must be a string"}
            kind_override = kind_override.lower()
            if kind_override not in ("press", "hold", "toggle", "set", "clear"):
                return {"ok": False, "error": f"invalid kind: {kind_override!r}"}
            resolved.kind = kind_override

        hand_override = req.get("hand")
        if hand_override is not None:
            if not isinstance(hand_override, str):
                return {"ok": False, "error": "'hand' must be a string"}
            hand_override = hand_override.lower()
            if hand_override not in ("any", "left", "right", "null"):
                return {
                    "ok": False,
                    "error": "'hand' must be any, left, right or null",
                }
            resolved.hand = hand_override

        if "value" in req:
            resolved.value = req["value"]
        if "ms" in req:
            ms = req["ms"]
            if not isinstance(ms, int) or isinstance(ms, bool) or ms < 0:
                return {"ok": False, "error": "'ms' must be a non-negative integer"}
            resolved.ms = ms

        error = self._validate(resolved)
        if error:
            return {"ok": False, "error": error}

        self._dispatch(resolved)
        return {
            "ok": True,
            "app": layer.app,
            "pid": layer.pid,
            "action": resolved.action.qualified,
            "type": resolved.action.type_name,
            "kind": resolved.kind,
            "hand": resolved.hand,
            "value": resolved.value,
            "ms": resolved.ms,
        }

    def _find_layer(self, app_name: str, pid: Any = None) -> LayerConnection | None:
        if pid is not None:
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                return None
            for layer in reversed(self.layers):
                if layer.pid == pid_int:
                    return layer

        wanted = normalize(app_name)
        candidates = [
            layer
            for layer in self.layers
            if layer.pid is not None
            and (normalize(layer.app) == wanted or wanted in normalize(layer.app))
        ]
        if not candidates:
            # Match by configured app name: [apps.VRChat] match = ["VRChat"]
            app_config = self.config.app_for(app_name)
            if app_config is not None:
                _key, cfg = app_config
                candidates = [
                    layer
                    for layer in self.layers
                    if layer.pid is not None and cfg.matches(layer.app)
                ]
        if not candidates:
            return None
        if len(candidates) > 1:
            log.warning(
                "multiple layers match %s; using the newest (pid %s). "
                "Use pid=... to disambiguate.",
                app_name,
                candidates[-1].pid,
            )
        return candidates[-1]

    def _app_config(self, requested: str, actual: str) -> AppConfig | None:
        found = self.config.app_for(requested)
        if found is not None:
            return found[1]
        found = self.config.app_for(actual)
        if found is not None:
            return found[1]
        return None

    def _resolve(
        self,
        layer: LayerConnection,
        app_config: AppConfig | None,
        command: str,
    ) -> Resolved | str:
        # 1. Explicit config command.
        cmd_cfg = self._config_command(app_config, command)
        if cmd_cfg is not None:
            action, candidates = layer.index.find(cmd_cfg.action)
            if action is None:
                if candidates:
                    return self._ambiguous(cmd_cfg.action, candidates)
                return (
                    f"configured action {cmd_cfg.action!r} was not found in "
                    f"{layer.app} (is the game fully loaded?)"
                )
            return Resolved(
                layer=layer,
                action=action,
                kind=cmd_cfg.type,
                value=cmd_cfg.value,
                hand=cmd_cfg.hand,
                ms=cmd_cfg.ms,
            )

        # 2. Built-in VRChat preset.
        preset = app_config.preset if app_config and app_config.preset else None
        if preset is None and "vrchat" in layer.app.lower():
            preset = "vrchat"
        if preset and preset.lower() == "vrchat":
            spec = vrchat.resolve(command)
            if spec is not None:
                action, candidates = layer.index.find(spec["action"])
                if action is None:
                    # Fall back to the command itself; some installations only
                    # expose the One_Hand variant.
                    action, candidates = layer.index.find(command)
                if action is not None:
                    spec_kind = str(spec.get("type", "press"))
                    if spec_kind == "auto":
                        spec_kind = "press" if action.type == "b" else "set"
                    return Resolved(
                        layer=layer,
                        action=action,
                        kind=spec_kind,
                        value=spec.get("value"),
                        hand=str(spec.get("hand", "any")),
                        ms=spec.get("ms"),
                    )
                if candidates:
                    return self._ambiguous(spec["action"], candidates)

        # 3. Auto-discovery by action name / qualified path.
        action, candidates = layer.index.find(command)
        if action is None:
            if candidates:
                return self._ambiguous(command, candidates)
            return (
                f"unknown command {command!r} for {layer.app}. "
                f"Try 'binding-linux list {layer.app}' to see discovered actions."
            )

        kind = "press" if action.type == "b" else "set"
        return Resolved(layer=layer, action=action, kind=kind)

    @staticmethod
    def _config_command(
        app_config: AppConfig | None, command: str
    ) -> CommandConfig | None:
        if app_config is None:
            return None
        exact = app_config.commands.get(command)
        if exact is not None:
            return exact
        wanted = normalize(command)
        for name, cfg in app_config.commands.items():
            if normalize(name) == wanted:
                return cfg
        return None

    @staticmethod
    def _ambiguous(command: str, candidates: list[Action]) -> str:
        lines = [
            f"  {a.qualified} ({a.type_name}, handle={a.handle:x})"
            for a in candidates[:20]
        ]
        more = "" if len(candidates) <= 20 else f"\n  ... and {len(candidates) - 20} more"
        return (
            f"command {command!r} is ambiguous; use set/action:\n"
            + "\n".join(lines)
            + more
        )

    def _validate(self, resolved: Resolved) -> str | None:
        action = resolved.action
        kind = resolved.kind

        if kind == "clear":
            return None

        if action.type == "b":
            if kind in ("press", "hold", "toggle"):
                if resolved.value is not None and not isinstance(resolved.value, bool):
                    return f"{action.qualified} is boolean; value must be true/false"
                return None
            if kind == "set":
                if resolved.value is None:
                    resolved.value = True
                if not isinstance(resolved.value, bool):
                    return f"{action.qualified} is boolean; value must be true/false"
                return None
            return f"unsupported kind {kind!r} for boolean action"

        if action.type == "f":
            if kind in ("press", "toggle"):
                return (
                    f"{action.qualified} is a float action; use "
                    f"--value <number> (and optionally --ms)"
                )
            if resolved.value is None:
                resolved.value = 1.0
            if not isinstance(resolved.value, (int, float)) or isinstance(
                resolved.value, bool
            ):
                return f"{action.qualified} is a float action; value must be a number"
            resolved.value = float(resolved.value)
            return None

        if action.type == "v":
            if kind in ("press", "toggle"):
                return (
                    f"{action.qualified} is a vector2 action; use "
                    f"--value X,Y (and optionally --ms)"
                )
            if resolved.value is None:
                return f"{action.qualified} requires --value X,Y"
            if not check_value(action, resolved.value):
                return f"{action.qualified} requires --value X,Y"
            x, y = resolved.value
            resolved.value = [float(x), float(y)]
            return None

        return f"action {action.qualified} has unsupported type {action.type!r}"

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def _dispatch(self, resolved: Resolved) -> None:
        layer = resolved.layer
        action = resolved.action
        hand = resolved.hand
        kind = resolved.kind

        if layer.closed:
            raise RuntimeError("layer disconnected before the command was sent")

        log.info(
            "trigger %s/%s kind=%s hand=%s value=%r ms=%s",
            layer.app,
            action.qualified,
            kind,
            hand,
            resolved.value,
            resolved.ms,
        )

        if kind == "clear":
            layer.send(layer_protocol.clear(action.handle, hand))
            return

        if kind == "toggle":
            key = (layer.app, action.handle, hand)
            state = not self._toggle_state.get(key, False)
            self._toggle_state[key] = state
            layer.send(layer_protocol.set_bool(action.handle, state, hand))
            return

        if kind == "set":
            self._send_value(layer, action, resolved.value, hand)
            if resolved.ms:
                self._schedule(
                    resolved.ms / 1000.0,
                    lambda: self._release(layer, action, hand),
                )
            return

        # press / hold
        if action.type == "b":
            layer.send(layer_protocol.set_bool(action.handle, True, hand))
            ms = resolved.ms
            if ms is None:
                ms = self.config.pulse_ms if kind == "press" else 500
            self._schedule(
                ms / 1000.0,
                lambda: layer.send(
                    layer_protocol.set_bool(action.handle, False, hand)
                ),
            )
            return

        if action.type in ("f", "v"):
            self._send_value(layer, action, resolved.value, hand)
            ms = resolved.ms
            if ms is None:
                ms = 500
            self._schedule(
                ms / 1000.0,
                lambda: self._release(layer, action, hand),
            )
            return

    @staticmethod
    def _send_value(
        layer: LayerConnection, action: Action, value: Any, hand: str
    ) -> None:
        if action.type == "b":
            layer.send(layer_protocol.set_bool(action.handle, bool(value), hand))
        elif action.type == "f":
            layer.send(layer_protocol.set_float(action.handle, float(value), hand))
        elif action.type == "v":
            x, y = value
            layer.send(
                layer_protocol.set_vector2(
                    action.handle, float(x), float(y), hand
                )
            )

    @staticmethod
    def _release(layer: LayerConnection, action: Action, hand: str) -> None:
        if layer.closed:
            return
        if action.type == "b":
            layer.send(layer_protocol.set_bool(action.handle, False, hand))
        elif action.type == "f":
            layer.send(layer_protocol.set_float(action.handle, 0.0, hand))
        elif action.type == "v":
            layer.send(layer_protocol.set_vector2(action.handle, 0.0, 0.0, hand))

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def _status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "pid": os.getpid(),
            "config": str(self.config.path),
            "socket": str(self.config.socket_path),
            "layer_socket": self.config.layer_socket,
            "pulse_ms": self.config.pulse_ms,
            "apps": [
                {
                    "app": layer.app,
                    "pid": layer.pid,
                    "exe": layer.exe,
                    "actions": len(layer.index.actions),
                    "connected_for": round(time.monotonic() - layer.connected_at, 1),
                }
                for layer in self.layers
                if layer.pid is not None
            ],
        }

    def _list(self, app: Any) -> dict[str, Any]:
        layers = list(self.layers)
        if isinstance(app, str) and app:
            wanted = normalize(app)
            selected = [
                layer
                for layer in layers
                if layer.pid is not None
                and (
                    normalize(layer.app) == wanted
                    or wanted in normalize(layer.app)
                    or (
                        (found := self.config.app_for(app)) is not None
                        and found[1].matches(layer.app)
                    )
                )
            ]
            if not selected:
                return {
                    "ok": False,
                    "error": f"{app!r} is not connected through the OpenXR layer",
                }
            layers = selected

        apps = []
        for layer in layers:
            if layer.pid is None:
                continue
            groups = layer.index.grouped()
            apps.append(
                {
                    "app": layer.app,
                    "pid": layer.pid,
                    "exe": layer.exe,
                    "actions": [
                        {
                            "handle": action.handle,
                            "set": action.set,
                            "name": action.name,
                            "localized": action.localized,
                            "type": action.type_name,
                        }
                        for actions in groups.values()
                        for action in actions
                    ],
                }
            )

        return {"ok": True, "apps": apps}

    # ------------------------------------------------------------------
    # Reload / shutdown
    # ------------------------------------------------------------------

    def reload(self) -> None:
        new_config = load_config(self.config.path)
        old = self.config
        if new_config.socket_path != old.socket_path:
            log.warning("daemon.socket changed; restart the daemon for it to take effect")
            new_config.socket_path = old.socket_path
        if new_config.layer_socket != old.layer_socket:
            log.warning(
                "daemon.layer_socket changed; restart the daemon for it to take effect"
            )
            new_config.layer_socket = old.layer_socket
        self.config = new_config
        log.info("config reloaded: %d apps", len(new_config.apps))

    def _close_servers(self) -> None:
        for sock in (self.cli_sock, self.layer_sock):
            if sock is not None:
                try:
                    self.selector.unregister(sock)
                except (KeyError, ValueError, OSError):
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        self.cli_sock = None
        self.layer_sock = None

        if self._cli_bound:
            try:
                self.config.socket_path.unlink()
            except OSError:
                pass
            self._cli_bound = False

    def close(self) -> None:
        for layer in list(self.layers):
            layer.close()
        self._close_servers()
        try:
            self.selector.close()
        except OSError:
            pass
        log.info("binding-linux daemon stopped")
