from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from binding_linux import vrchat
from binding_linux.actions import Action, ActionIndex, normalize


class NormalizeTests(unittest.TestCase):
    def test_normalize(self) -> None:
        self.assertEqual(normalize("Toggle Microphone"), "togglemicrophone")
        self.assertEqual(normalize("toggle_microphone"), "togglemicrophone")
        self.assertEqual(normalize("global/Mic"), "globalmic")


class VRChatPresetTests(unittest.TestCase):
    def test_common_aliases(self) -> None:
        self.assertEqual(vrchat.resolve("mic")["action"], "global/mic")
        self.assertEqual(
            vrchat.resolve("Toggle Microphone")["action"], "global/mic"
        )
        self.assertEqual(
            vrchat.resolve("personal_mirror")["action"],
            "global/personal_mirror",
        )
        self.assertEqual(vrchat.resolve("action_menu")["action"], "global/action_menu")

    def test_convenience_commands(self) -> None:
        move = vrchat.resolve("moveforward")
        self.assertIsNotNone(move)
        assert move is not None
        self.assertEqual(move["action"], "global/move")
        self.assertEqual(move["type"], "vector2")
        self.assertEqual(move["value"], [0.0, 1.0])

    def test_unknown(self) -> None:
        self.assertIsNone(vrchat.resolve("does_not_exist"))


class ActionIndexTests(unittest.TestCase):
    def test_find_qualified_and_alias(self) -> None:
        idx = ActionIndex()
        idx.add(
            Action(
                handle=1,
                type="b",
                set="global",
                name="mic",
                localized="mic",
                subactions=["/user/hand/left", "/user/hand/right"],
            )
        )
        idx.add(
            Action(
                handle=2,
                type="b",
                set="menu",
                name="confirm",
                localized="confirm",
            )
        )

        action, candidates = idx.find("mic")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.handle, 1)
        self.assertEqual(candidates, [action])

        action, _ = idx.find("global/mic")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.handle, 1)

        action, _ = idx.find("confirm")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.handle, 2)

    def test_internal_actions_are_filtered(self) -> None:
        idx = ActionIndex()
        idx.add(Action(1, "b", "global", "mic"))
        idx.add(Action(2, "b", "global", "mic_tgl"))
        idx.add(Action(3, "b", "xrizer-info-set", "xrizer-info-action"))
        idx.add(Action(4, "o", "global", "pose"))

        self.assertEqual(set(idx.actions), {1})

    def test_duplicate_registration_is_replaced(self) -> None:
        idx = ActionIndex()
        idx.add(Action(1, "b", "global", "camera"))
        idx.add(Action(2, "b", "global", "camera"))

        self.assertEqual(list(idx.actions), [2])
        action, candidates = idx.find("global/camera")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.handle, 2)
        self.assertEqual(len(candidates), 1)

        # Re-reporting the same handle must not duplicate index entries.
        idx.add(Action(2, "b", "global", "camera"))
        action, candidates = idx.find("global/camera")
        self.assertIsNotNone(action)
        self.assertEqual(len(candidates), 1)

    def test_ambiguous(self) -> None:
        idx = ActionIndex()
        idx.add(Action(1, "b", "one_hand", "camera"))
        idx.add(Action(2, "b", "global", "camera"))
        idx.add(Action(3, "b", "menu", "camera"))

        action, candidates = idx.find("camera")
        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual(action.set, "global")
        self.assertEqual(len(candidates), 3)


if __name__ == "__main__":
    unittest.main()
