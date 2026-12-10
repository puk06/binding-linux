"""TOML configuration."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ConfigError",
    "CommandConfig",
    "AppConfig",
    "Config",
    "load_config",
    "default_config_path",
    "example_config",
]

DEFAULT_SOCKET = "$XDG_RUNTIME_DIR/binding-linux.sock"
DEFAULT_LAYER_SOCKET = "binding-linux-layer"


class ConfigError(RuntimeError):
    pass


@dataclass
class CommandConfig:
    action: str
    type: str = "press"
    value: Any = None
    hand: str = "any"
    ms: int | None = None
    description: str | None = None


@dataclass
class AppConfig:
    match: list[str] = field(default_factory=list)
    preset: str | None = None
    commands: dict[str, CommandConfig] = field(default_factory=dict)

    def matches(self, app_name: str) -> bool:
        if not self.match:
            return False
        candidate = app_name.lower()
        for pattern in self.match:
            p = pattern.lower()
            if candidate == p or candidate.startswith(p) or p in candidate:
                return True
        return False


@dataclass
class Config:
    path: Path
    socket_path: Path
    layer_socket: str = DEFAULT_LAYER_SOCKET
    pulse_ms: int = 150
    default_app: str | None = None
    apps: dict[str, AppConfig] = field(default_factory=dict)

    def app_for(self, app_name: str) -> tuple[str, AppConfig] | None:
        for key, app in self.apps.items():
            if key.lower() == app_name.lower() or app.matches(app_name):
                return key, app
        return None


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "binding-linux" / "config.toml"
    return Path.home() / ".config" / "binding-linux" / "config.toml"


def _expand_path(value: str) -> Path:
    # os.path.expandvars leaves unknown variables untouched.  A user service
    # normally has XDG_RUNTIME_DIR, but make a missing one harmless.
    if "$XDG_RUNTIME_DIR" in value and not os.environ.get("XDG_RUNTIME_DIR"):
        value = value.replace("$XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    value = os.path.expandvars(os.path.expanduser(value))
    return Path(value)


def _as_list(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ConfigError(f"{what} must be a string or an array of strings")


def _parse_command(name: str, raw: Any) -> CommandConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"apps.*.commands.{name} must be a table")

    action = raw.get("action")
    if not isinstance(action, str) or not action:
        raise ConfigError(
            f"apps.*.commands.{name}.action must be a non-empty string"
        )

    kind = raw.get("type", "press")
    if not isinstance(kind, str):
        raise ConfigError(f"apps.*.commands.{name}.type must be a string")
    kind = kind.lower()
    if kind not in ("press", "hold", "toggle", "set", "clear"):
        raise ConfigError(
            f"apps.*.commands.{name}.type must be one of "
            "press, hold, toggle, set, clear"
        )

    hand = str(raw.get("hand", "any")).lower()
    if hand not in ("any", "left", "right", "null"):
        raise ConfigError(
            f"apps.*.commands.{name}.hand must be any, left, right or null"
        )

    ms = raw.get("ms")
    if ms is not None:
        if not isinstance(ms, int) or isinstance(ms, bool) or ms < 1:
            raise ConfigError(f"apps.*.commands.{name}.ms must be a positive integer")

    value = raw.get("value")
    if kind in ("set", "hold") and value is None:
        # For hold, a missing value means "true/1.0" for booleans/floats.
        # We leave it as None and let the daemon infer from the action type.
        pass

    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        raise ConfigError(
            f"apps.*.commands.{name}.description must be a string"
        )

    return CommandConfig(
        action=action,
        type=kind,
        value=value,
        hand=hand,
        ms=ms,
        description=description,
    )


def load_config(path: Path | None = None) -> Config:
    path = Path(path) if path is not None else default_config_path()

    if not path.exists():
        # A missing config is fine: the built-in VRChat preset and auto
        # discovery still work.  Only paths are defaulted here.
        data: dict[str, Any] = {}
    else:
        try:
            with path.open("rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"could not read {path}: {exc}") from exc

    daemon = data.get("daemon", {})
    if not isinstance(daemon, dict):
        raise ConfigError("daemon must be a table")

    socket_raw = daemon.get("socket", DEFAULT_SOCKET)
    if not isinstance(socket_raw, str) or not socket_raw:
        raise ConfigError("daemon.socket must be a non-empty string")

    layer_socket = daemon.get("layer_socket", DEFAULT_LAYER_SOCKET)
    if not isinstance(layer_socket, str) or not layer_socket:
        raise ConfigError("daemon.layer_socket must be a non-empty string")

    pulse_ms = daemon.get("pulse_ms", 150)
    if not isinstance(pulse_ms, int) or isinstance(pulse_ms, bool):
        raise ConfigError("daemon.pulse_ms must be an integer")
    pulse_ms = max(10, min(5000, pulse_ms))

    default_app = daemon.get("default_app")
    if default_app is not None and not isinstance(default_app, str):
        raise ConfigError("daemon.default_app must be a string")

    apps: dict[str, AppConfig] = {}
    raw_apps = data.get("apps", {})
    if not isinstance(raw_apps, dict):
        raise ConfigError("apps must be a table")

    for app_name, raw_app in raw_apps.items():
        if not isinstance(raw_app, dict):
            raise ConfigError(f"apps.{app_name} must be a table")

        match = _as_list(raw_app.get("match", [app_name]), f"apps.{app_name}.match")
        preset = raw_app.get("preset")
        if preset is not None and not isinstance(preset, str):
            raise ConfigError(f"apps.{app_name}.preset must be a string")

        commands: dict[str, CommandConfig] = {}
        raw_commands = raw_app.get("commands", {})
        if not isinstance(raw_commands, dict):
            raise ConfigError(f"apps.{app_name}.commands must be a table")
        for command_name, raw_command in raw_commands.items():
            commands[command_name] = _parse_command(
                f"{app_name}.{command_name}", raw_command
            )

        apps[app_name] = AppConfig(
            match=match,
            preset=preset,
            commands=commands,
        )

    return Config(
        path=path,
        socket_path=_expand_path(socket_raw),
        layer_socket=layer_socket,
        pulse_ms=pulse_ms,
        default_app=default_app,
        apps=apps,
    )


def example_config() -> str:
    return """\
# binding-linux configuration
#
# The daemon holds a connection to the OpenXR layer that is loaded inside
# games.  The CLI sends a short request and exits.

[daemon]
# Unix socket used by the CLI.
socket = "$XDG_RUNTIME_DIR/binding-linux.sock"

# Abstract Unix socket used by the in-game OpenXR layer.
# The layer also honors BINDING_LINUX_LAYER_SOCKET.
layer_socket = "binding-linux-layer"

# How long a "press" is held, in milliseconds.
pulse_ms = 150

# Used when the command is written without "App:".
#default_app = "VRChat"

[apps.VRChat]
# xrizer reports the Windows executable name as the OpenXR application name.
match = ["VRChat"]
preset = "vrchat"

# Optional aliases.  Built-in VRChat action names such as "mic",
# "action_menu" or "global/personal_mirror" already work without this.
[apps.VRChat.commands.speak]
action = "global/mic"
type = "press"
description = "Toggle microphone"

[apps.VRChat.commands.walk]
action = "global/move"
type = "hold"
value = [0.0, 1.0]
ms = 1000
hand = "any"
"""
