"""binding-linux command line interface."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import ConfigError, default_config_path, example_config, load_config
from .protocol import RequestError, request

__all__ = ["main"]

log = logging.getLogger("binding_linux.cli")

_LAYER_MANIFEST = "binding_linux.json"
_LAYER_LIBRARY = "libbinding_linux_layer.so"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _layer_install_dir(system: bool, custom: str | None) -> Path:
    if custom:
        return Path(os.path.expandvars(os.path.expanduser(custom)))
    if system:
        return Path("/usr/share/openxr/1/api_layers/implicit.d")
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "openxr" / "1" / "api_layers" / "implicit.d"
    return Path.home() / ".local" / "share" / "openxr" / "1" / "api_layers" / "implicit.d"


def _layer_sources() -> tuple[Path | None, Path | None]:
    root = _repo_root()
    candidates = [
        root / "layer" / "build" / "libbinding_linux_layer.so",
        root / "layer" / "libbinding_linux_layer.so",
    ]
    library = next((p for p in candidates if p.exists()), None)
    manifest = root / "layer" / "build" / "binding_linux.json"
    if not manifest.exists():
        manifest = root / "layer" / "manifest.json"
    return library, manifest


def _parse_value(text: str) -> Any:
    low = text.strip().lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    if "," in text or " " in text.strip():
        parts = [p for p in text.replace(",", " ").split() if p]
        if len(parts) == 2:
            try:
                return [float(parts[0]), float(parts[1])]
            except ValueError:
                return text
    try:
        if any(ch in text for ch in ".eE"):
            return float(text)
        return int(text)
    except ValueError:
        return text


def _socket_path(args: argparse.Namespace) -> tuple[Path, str]:
    config = load_config(Path(args.config))
    socket_path = Path(args.socket) if args.socket else config.socket_path
    layer_socket = args.layer_socket or config.layer_socket
    return socket_path, layer_socket


def _send(args: argparse.Namespace, payload: dict[str, Any]) -> dict[str, Any]:
    socket_path, _ = _socket_path(args)
    return request(socket_path, payload)


def _print_status(data: dict[str, Any]) -> None:
    if not data.get("ok"):
        print(f"error: {data.get('error')}", file=sys.stderr)
        return

    print(f"daemon: running (pid {data.get('pid')})")
    print(f"  config:       {data.get('config')}")
    print(f"  CLI socket:   {data.get('socket')}")
    print(f"  layer socket: {data.get('layer_socket')}")
    print(f"  pulse:        {data.get('pulse_ms')} ms")

    apps = data.get("apps") or []
    if not apps:
        print("  apps:         none (start a game with the layer installed)")
        return

    print("  apps:")
    for app in apps:
        print(
            f"    {app['app']} (pid {app['pid']}) — "
            f"{app['actions']} actions, connected {app['connected_for']}s"
        )
        if app.get("exe"):
            print(f"      exe: {app['exe']}")


def _print_list(data: dict[str, Any], set_filter: str | None = None) -> None:
    if not data.get("ok"):
        print(f"error: {data.get('error')}", file=sys.stderr)
        return

    apps = data.get("apps") or []
    if not apps:
        print("no applications connected")
        return

    for app in apps:
        print(f"{app['app']} (pid {app['pid']})")
        groups: dict[str, list[dict[str, Any]]] = {}
        for action in app.get("actions", []):
            if set_filter and action["set"].lower() != set_filter.lower():
                continue
            groups.setdefault(action["set"], []).append(action)

        for set_name in sorted(groups):
            print(f"  [{set_name}]")
            for action in groups[set_name]:
                label = action["name"]
                if (
                    action.get("localized")
                    and action["localized"].lower() != label.lower()
                ):
                    label += f"  ({action['localized']})"
                print(f"    {label:28} {action['type']:8} {action['handle']:x}")
        print()


def _doctor(args: argparse.Namespace) -> int:
    ok = True
    socket_path, _ = _socket_path(args)
    install_dir = _layer_install_dir(False, getattr(args, "layer_dir", None))

    print(f"config:      {args.config}")
    if Path(args.config).exists():
        print("  exists")
    else:
        print("  missing (using defaults + built-in VRChat preset)")

    print(f"CLI socket:  {socket_path}")
    try:
        status = request(socket_path, {"op": "status"}, timeout=2.0)
        _print_status(status)
    except RequestError as exc:
        ok = False
        print(f"  daemon:     NOT RUNNING ({exc})")
        print("  start it with: systemctl --user start binding-linux")
        print("             or: binding-linux daemon -v")

    print(f"layer dir:   {install_dir}")
    manifest = install_dir / _LAYER_MANIFEST
    library = install_dir / _LAYER_LIBRARY
    if manifest.exists():
        print("  manifest:   OK")
    else:
        ok = False
        print("  manifest:   MISSING (run: binding-linux install-layer)")
    if library.exists():
        print("  library:    OK")
    else:
        ok = False
        print("  library:    MISSING (build with: make layer, then install-layer)")

    if os.environ.get("BINDING_LINUX_DISABLE"):
        ok = False
        print("BINDING_LINUX_DISABLE is set: the layer will not load")

    print()
    if ok:
        print("basic checks passed")
    else:
        print("some checks failed; see above")
        print()
        print("If the layer is installed but a game does not appear:")
        print("  - restart the game (the layer is loaded at OpenXR instance creation)")
        print("  - check the xrizer/SteamVR log for 'XR_APILAYER_binding_linux'")
        print("  - Steam/Proton may hide ~/.local/share; try the launch wrapper:")
        print("      XR_API_LAYER_PATH=<layer dir> \\")
        print("      XR_ENABLE_API_LAYERS=XR_APILAYER_binding_linux %command%")
    return 0 if ok else 1


def _install_layer(args: argparse.Namespace) -> int:
    library, manifest = _layer_sources()
    if library is None or manifest is None or not manifest.exists():
        print(
            "layer is not built. Run:\n"
            "  make layer\n"
            "then retry.",
            file=sys.stderr,
        )
        return 1

    target = _layer_install_dir(args.system, args.dir)
    target.mkdir(parents=True, exist_ok=True)

    if args.system and os.geteuid() != 0:
        print("--system requires root (use sudo)", file=sys.stderr)
        return 1

    dest_lib = target / _LAYER_LIBRARY
    dest_manifest = target / _LAYER_MANIFEST

    if (dest_lib.exists() or dest_manifest.exists()) and not args.force:
        print(
            f"{target} already contains a binding-linux layer; use --force to overwrite",
            file=sys.stderr,
        )
        return 1

    shutil.copy2(library, dest_lib)
    shutil.copy2(manifest, dest_manifest)
    print(f"installed layer to {target}")
    print(f"  {dest_lib}")
    print(f"  {dest_manifest}")
    print()
    print("Restart the game (or the VR runtime) so the OpenXR loader picks it up.")
    return 0


def _uninstall_layer(args: argparse.Namespace) -> int:
    target = _layer_install_dir(args.system, args.dir)
    removed = 0
    for name in (_LAYER_MANIFEST, _LAYER_LIBRARY):
        path = target / name
        try:
            path.unlink()
            removed += 1
            print(f"removed {path}")
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"could not remove {path}: {exc}", file=sys.stderr)
            return 1
    if removed == 0:
        print(f"nothing to remove in {target}")
    return 0


def _cmd_daemon(args: argparse.Namespace) -> int:
    from .daemon import Daemon

    try:
        daemon = Daemon(
            Path(args.config),
            socket_path=Path(args.socket) if args.socket else None,
            layer_socket=args.layer_socket,
        )
    except (ConfigError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    daemon.run()
    return 0


def _cmd_trigger(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {"op": "trigger", "spec": args.spec}
    if args.kind:
        payload["kind"] = args.kind
    if args.value is not None:
        payload["value"] = _parse_value(args.value)
    if args.hand:
        payload["hand"] = args.hand
    if args.ms is not None:
        payload["ms"] = args.ms
    if args.pid is not None:
        payload["pid"] = args.pid

    try:
        data = _send(args, payload)
    except RequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not data.get("ok"):
        print(f"error: {data.get('error')}", file=sys.stderr)
        return 1

    print(
        f"{data['app']}: {data['action']} ({data['type']}) "
        f"kind={data['kind']} hand={data['hand']}"
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    try:
        data = _send(args, {"op": "list", "app": args.app})
    except RequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_list(data, args.set)
    return 0 if data.get("ok") else 1


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        data = _send(args, {"op": "status"})
    except RequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_status(data)
    return 0 if data.get("ok") else 1


def _cmd_reload(args: argparse.Namespace) -> int:
    try:
        data = _send(args, {"op": "reload"})
    except RequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not data.get("ok"):
        print(f"error: {data.get('error')}", file=sys.stderr)
        return 1
    print(f"reloaded {data.get('apps')} app(s)")
    return 0


def _cmd_stop(args: argparse.Namespace) -> int:
    try:
        data = _send(args, {"op": "shutdown"})
    except RequestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not data.get("ok"):
        print(f"error: {data.get('error')}", file=sys.stderr)
        return 1
    print("daemon stopped")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.config)
    if path.exists() and not args.force:
        print(f"{path} already exists; use --force to overwrite", file=sys.stderr)
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(example_config(), encoding="utf-8")
    print(f"wrote {path}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="binding-linux",
        description=(
            "Trigger SteamVR/OpenXR actions in running games. "
            "Use 'binding-linux \"VRChat:mic\"' for a one-shot trigger."
        ),
    )
    parser.add_argument("-c", "--config", default=str(default_config_path()))
    parser.add_argument("--socket", default=None, help="daemon CLI socket")
    parser.add_argument("--layer-socket", default=None, help="daemon layer socket")
    parser.add_argument("-v", "--verbose", action="count", default=0)
    parser.add_argument("-q", "--quiet", action="count", default=0)
    parser.add_argument("--version", action="version", version=f"binding-linux {__version__}")

    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("trigger", help="trigger a binding")
    p.add_argument("spec")
    p.add_argument("--kind", choices=["press", "hold", "toggle", "set", "clear"])
    p.add_argument("--value", default=None)
    p.add_argument("--hand", choices=["any", "left", "right", "null"])
    p.add_argument("--ms", type=int, default=None)
    p.add_argument("--pid", type=int, default=None)

    p = sub.add_parser("list", help="list discovered actions")
    p.add_argument("app", nargs="?")
    p.add_argument("--set", default=None, help="filter by action set")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("status", help="show daemon status")
    p.add_argument("--json", action="store_true")

    sub.add_parser("doctor", help="check layer installation and daemon status")

    sub.add_parser("reload", help="reload the daemon config")
    sub.add_parser("stop", help="stop the daemon")

    p = sub.add_parser("init", help="write an example config")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("install-layer", help="install the OpenXR layer")
    p.add_argument("--system", action="store_true")
    p.add_argument("--dir", default=None)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("uninstall-layer", help="remove the OpenXR layer")
    p.add_argument("--system", action="store_true")
    p.add_argument("--dir", default=None)

    p = sub.add_parser("daemon", help="run the daemon in the foreground")
    p.add_argument("--socket", default=argparse.SUPPRESS)
    p.add_argument("--layer-socket", default=argparse.SUPPRESS)
    p.add_argument("-v", "--verbose", action="count", default=argparse.SUPPRESS)
    p.add_argument("-q", "--quiet", action="count", default=argparse.SUPPRESS)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # `binding-linux "VRChat:mic"` is the common case.  Split leading global
    # options from the command, then insert an implicit `trigger` if the first
    # remaining token is not a known subcommand.
    known = {
        "trigger",
        "list",
        "status",
        "doctor",
        "reload",
        "stop",
        "init",
        "install-layer",
        "uninstall-layer",
        "daemon",
    }
    value_opts = {"-c", "--config", "--socket", "--layer-socket"}
    flag_opts = {"-v", "--verbose", "-q", "--quiet"}

    prefix: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in value_opts:
            prefix.extend(argv[i : i + 2])
            i += 2
            continue
        if any(
            arg.startswith(opt + "=")
            for opt in ("--config", "--socket", "--layer-socket")
        ):
            prefix.append(arg)
            i += 1
            continue
        if arg in flag_opts:
            prefix.append(arg)
            i += 1
            continue
        break

    rest = argv[i:]
    if rest and not rest[0].startswith("-") and rest[0] not in known:
        rest = ["trigger", *rest]

    parser = _build_parser()
    args = parser.parse_args(prefix + rest)

    level = logging.WARNING
    if args.verbose:
        level = logging.INFO
    if args.verbose >= 2:
        level = logging.DEBUG
    if args.quiet:
        level = logging.ERROR
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
    )

    try:
        if args.command is None:
            parser.print_help()
            return 2
        if args.command == "daemon":
            return _cmd_daemon(args)
        if args.command == "trigger":
            return _cmd_trigger(args)
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "reload":
            return _cmd_reload(args)
        if args.command == "stop":
            return _cmd_stop(args)
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "install-layer":
            return _install_layer(args)
        if args.command == "uninstall-layer":
            return _uninstall_layer(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 2
