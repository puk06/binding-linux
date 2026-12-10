"""Action discovery and name resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

__all__ = ["Action", "ActionIndex", "normalize"]


def normalize(value: str) -> str:
    """Case/punctuation-insensitive key used for friendly matching."""
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _is_internal(action: "Action") -> bool:
    name = action.name.lower()
    set_name = action.set.lower()

    if set_name.startswith("xrizer-"):
        return True
    if name.startswith("xrizer-"):
        return True
    if name.endswith(
        ("_grabactionf", "_grabactionv", "_tgl", "_dbl", "_asfloat")
    ):
        return True
    if "dpad-parent" in name or "dpad-active" in name or "dpad-haptic" in name:
        return True
    return action.type not in ("b", "f", "v")


@dataclass
class Action:
    handle: int
    type: str
    set: str
    name: str
    localized: str = ""
    subactions: list[str] = field(default_factory=list)

    @property
    def display(self) -> str:
        if self.localized and self.localized.lower() != self.name.lower():
            return f"{self.name} ({self.localized})"
        return self.name

    @property
    def qualified(self) -> str:
        return f"{self.set}/{self.name}"

    @property
    def type_name(self) -> str:
        return {"b": "bool", "f": "float", "v": "vector2", "o": "other"}.get(
            self.type, self.type
        )

    def keys(self) -> Iterable[str]:
        yield normalize(self.name)
        yield normalize(self.qualified)
        yield normalize(f"{self.set}{self.name}")
        yield normalize(f"{self.set}:{self.name}")
        if self.localized:
            yield normalize(self.localized)


class ActionIndex:
    """Index of actions registered by one layer connection."""

    def __init__(self) -> None:
        self.actions: dict[int, Action] = {}
        self._index: dict[str, list[Action]] = {}

    def add(self, action: Action) -> None:
        if _is_internal(action):
            return

        # The same handle can be reported again after a reconnect, and some
        # runtimes reload an action manifest and hand out a new handle for the
        # same set/name/type.  Keep exactly one canonical entry.
        self.remove(action.handle)
        for existing in list(self.actions.values()):
            if (
                existing.handle != action.handle
                and existing.set == action.set
                and existing.name == action.name
                and existing.type == action.type
            ):
                self.remove(existing.handle)

        self.actions[action.handle] = action
        for key in set(action.keys()):
            if not key:
                continue
            self._index.setdefault(key, []).append(action)

    def remove(self, handle: int) -> None:
        action = self.actions.pop(handle, None)
        if action is None:
            return
        for key in set(action.keys()):
            bucket = self._index.get(key)
            if not bucket:
                continue
            self._index[key] = [a for a in bucket if a.handle != handle]
            if not self._index[key]:
                del self._index[key]

    def get(self, handle: int) -> Action | None:
        return self.actions.get(handle)

    def find(self, command: str) -> tuple[Action | None, list[Action]]:
        """Return (unique match, candidates)."""
        command = command.strip()
        if not command:
            return None, []

        if "/" in command:
            set_part, name_part = command.split("/", 1)
            matches = [
                a
                for a in self.actions.values()
                if normalize(a.set) == normalize(set_part)
                and normalize(a.name) == normalize(name_part)
            ]
            if matches:
                return self._prefer(matches)

        if ":" in command:
            set_part, name_part = command.split(":", 1)
            matches = [
                a
                for a in self.actions.values()
                if normalize(a.set) == normalize(set_part)
                and normalize(a.name) == normalize(name_part)
            ]
            if matches:
                return self._prefer(matches)

        key = normalize(command)
        matches = list(self._index.get(key, []))
        if matches:
            return self._prefer(matches)

        # Useful for "global mic" style input.
        if " " in command:
            set_part, name_part = command.split(None, 1)
            matches = [
                a
                for a in self.actions.values()
                if normalize(a.set) == normalize(set_part)
                and normalize(a.name) == normalize(name_part)
            ]
            if matches:
                return self._prefer(matches)

        return None, []

    @staticmethod
    def _prefer(matches: list[Action]) -> tuple[Action | None, list[Action]]:
        unique: dict[int, Action] = {}
        for action in matches:
            unique[action.handle] = action
        values = list(unique.values())

        if len(values) == 1:
            return values[0], values

        global_actions = [a for a in values if a.set.lower() == "global"]
        if len(global_actions) == 1:
            return global_actions[0], values

        # Prefer the exact action name over localized-name collisions.
        return None, values

    def grouped(self) -> dict[str, list[Action]]:
        groups: dict[str, list[Action]] = {}
        for action in self.actions.values():
            groups.setdefault(action.set, []).append(action)
        for actions in groups.values():
            actions.sort(key=lambda a: (a.name.lower(), a.handle))
        return dict(sorted(groups.items()))


def check_value(action: Action, value: Any) -> bool:
    """Loose validation of a user supplied value for an action type."""
    if action.type == "b":
        return isinstance(value, bool)
    if action.type == "f":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if action.type == "v":
        return (
            isinstance(value, (list, tuple))
            and len(value) == 2
            and all(isinstance(v, (int, float)) for v in value)
        )
    return False
