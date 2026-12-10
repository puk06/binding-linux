from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from binding_linux.daemon import Daemon
from binding_linux.protocol import RequestError, request


class MockLayer:
    def __init__(self, name: str):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect("\0" + name)
        self.buffer = b""

    def send(self, line: str) -> None:
        self.sock.sendall(line.encode())

    def read_line(self, timeout: float = 2.0) -> str:
        self.sock.settimeout(timeout)
        while b"\n" not in self.buffer:
            data = self.sock.recv(65536)
            if not data:
                raise EOFError
            self.buffer += data
        line, self.buffer = self.buffer.split(b"\n", 1)
        return line.decode()

    def close(self) -> None:
        self.sock.close()


class DaemonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.socket_path = self.tmp / "cli.sock"
        self.layer_name = f"binding-linux-test-{os.getpid()}-{id(self)}"
        self.config_path = self.tmp / "config.toml"
        self.config_path.write_text(
            f"""[daemon]
socket = "{self.socket_path}"
layer_socket = "{self.layer_name}"
pulse_ms = 50
""",
            encoding="utf-8",
        )
        self.daemon = Daemon(self.config_path)
        self.thread = threading.Thread(target=self.daemon.run, daemon=True)
        self.thread.start()
        self._wait_for_socket()

    def tearDown(self) -> None:
        try:
            request(self.socket_path, {"op": "shutdown"}, timeout=1.0)
        except RequestError:
            pass
        self.thread.join(timeout=2.0)
        try:
            self.socket_path.unlink()
        except OSError:
            pass

    def _wait_for_socket(self) -> None:
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if self.socket_path.exists():
                return
            time.sleep(0.01)
        self.fail("daemon socket did not appear")

    def _connect_layer(self) -> MockLayer:
        layer = MockLayer(self.layer_name)
        layer.send("HELLO\t1\t4242\tVRChat\t/path/VRChat.exe\n")
        layer.send(
            "ACTION\t1\tb\tglobal\tmic\tmic\t"
            "%2Fuser%2Fhand%2Fleft,%2Fuser%2Fhand%2Fright\n"
        )
        layer.send("ACTION\t2\tv\tglobal\tmove\tmove\t\n")
        time.sleep(0.1)
        return layer

    def test_status_and_list(self) -> None:
        layer = self._connect_layer()
        try:
            status = request(self.socket_path, {"op": "status"})
            self.assertTrue(status["ok"])
            self.assertEqual(status["apps"][0]["app"], "VRChat")
            self.assertEqual(status["apps"][0]["actions"], 2)

            listed = request(self.socket_path, {"op": "list", "app": "VRChat"})
            self.assertTrue(listed["ok"])
            names = {a["name"] for a in listed["apps"][0]["actions"]}
            self.assertEqual(names, {"mic", "move"})
        finally:
            layer.close()

    def test_press_and_release(self) -> None:
        layer = self._connect_layer()
        try:
            result = request(
                self.socket_path,
                {"op": "trigger", "spec": "VRChat:mic"},
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["action"], "global/mic")

            self.assertEqual(layer.read_line(), "SET\t1\tb\t1\tany")
            self.assertEqual(layer.read_line(timeout=1.0), "SET\t1\tb\t0\tany")
        finally:
            layer.close()

    def test_toggle(self) -> None:
        layer = self._connect_layer()
        try:
            request(
                self.socket_path,
                {"op": "trigger", "spec": "VRChat:mic", "kind": "toggle"},
            )
            self.assertEqual(layer.read_line(), "SET\t1\tb\t1\tany")
            request(
                self.socket_path,
                {"op": "trigger", "spec": "VRChat:mic", "kind": "toggle"},
            )
            self.assertEqual(layer.read_line(), "SET\t1\tb\t0\tany")
        finally:
            layer.close()

    def test_vector2(self) -> None:
        layer = self._connect_layer()
        try:
            result = request(
                self.socket_path,
                {
                    "op": "trigger",
                    "spec": "VRChat:move",
                    "value": [0.0, 1.0],
                    "ms": 50,
                },
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(layer.read_line(), "SET\t2\tv\t0\t1\tany")
            self.assertEqual(layer.read_line(timeout=1.0), "SET\t2\tv\t0\t0\tany")
        finally:
            layer.close()

    def test_unknown_action(self) -> None:
        layer = self._connect_layer()
        try:
            result = request(
                self.socket_path,
                {"op": "trigger", "spec": "VRChat:no_such_action"},
            )
            self.assertFalse(result["ok"])
            self.assertIn("unknown command", result["error"])
        finally:
            layer.close()

    def test_not_connected(self) -> None:
        result = request(
            self.socket_path,
            {"op": "trigger", "spec": "VRChat:mic"},
        )
        self.assertFalse(result["ok"])
        self.assertIn("not connected", result["error"])


if __name__ == "__main__":
    unittest.main()
