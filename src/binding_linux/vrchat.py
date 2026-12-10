"""Built-in convenience aliases for VRChat's SteamVR actions.

The OpenXR layer reports raw action names such as ``mic`` in the ``global``
action set.  These aliases make the CLI pleasant to use without having to
memorise the manifest paths.  Raw paths (``global/mic``) always work too.
"""

from __future__ import annotations

from typing import Any

# alias -> "set/action"
ALIASES: dict[str, str] = {
    # Global / miscellaneous
    "mic": "global/mic",
    "voice": "global/mic",
    "togglemicrophone": "global/mic",
    "toggle_microphone": "global/mic",
    "mute": "global/mic",
    "quickmenu": "global/quick_menu",
    "quick_menu": "global/quick_menu",
    "actionmenu": "global/action_menu",
    "action_menu": "global/action_menu",
    "mainmenu": "global/main_menu",
    "main_menu": "global/main_menu",
    "menu": "global/menu",
    "camera": "global/camera",
    "opencamera": "global/camera",
    "open_camera": "global/camera",
    "streamcamera": "global/stream_camera",
    "stream_camera": "global/stream_camera",
    "openstreamcamera": "global/stream_camera",
    "personalmirror": "global/personal_mirror",
    "personal_mirror": "global/personal_mirror",
    "mirror": "global/personal_mirror",
    "togglepersonalmirror": "global/personal_mirror",
    "personalmirrorlock": "global/personal_mirror_lock",
    "personal_mirror_lock": "global/personal_mirror_lock",
    "personalmirrorgrabbing": "global/personal_mirror_lock",
    "togglepersonalmirrorgrabbing": "global/personal_mirror_lock",
    "facemirror": "global/face_mirror",
    "face_mirror": "global/face_mirror",
    "togglefacemirror": "global/face_mirror",
    "earmuffs": "global/earmuffs",
    "toggleearmuffs": "global/earmuffs",
    "gesturetoggle": "global/gesture_toggle",
    "gesture_toggle": "global/gesture_toggle",
    "gesture": "global/gesture_toggle",
    "hud": "global/hud",
    "togglehud": "global/hud",
    "nameplates": "global/nameplates",
    "cyclenameplatemode": "global/nameplates",
    "nameplate": "global/nameplates",
    "chatbox": "global/chatbox",
    "openchatbox": "global/chatbox",
    "open_chatbox": "global/chatbox",
    "safemode": "global/safe_mode",
    "safe_mode": "global/safe_mode",
    "activatesafemode": "global/safe_mode",
    "panic": "global/safe_mode",
    "headsetonhead": "global/headsetonhead",
    "proximitysensor": "global/headsetonhead",
    "jump": "global/jump",
    "interact": "global/interact",
    "grab": "global/grab",
    "drop": "global/drop",
    "move": "global/move",
    "rotate": "global/rotate",
    "scroll": "global/scroll",
    "udonmenu": "global/udon_menu",
    "udon_menu": "global/udon_menu",
    "udontriggeraxis": "global/trigger_axis",
    "udongripaxis": "global/grip_axis",
    "udonstickclick": "global/stick_click",
    "startmove": "global/start_move",
    "startrotate": "global/start_rotate",
    "continuemove": "global/continue_move",
    "continuerotate": "global/continue_rotate",
    # Menu action set
    "confirm": "menu/confirm",
    "menuselect": "menu/confirm",
    "back": "menu/back",
    "menuback": "menu/back",
    "tab": "menu/tab",
    "menutab": "menu/tab",
    "menuscroll": "menu/scroll",
    "quickmenuclose": "menu/quick_menu_close",
    "closemenus": "menu/quick_menu_close",
    "drag": "menu/drag",
    # Action Menu action set
    "select": "action_menu/select",
    "actionmenuselect": "action_menu/select",
    "axis": "action_menu/axis",
    "actionmenuaxis": "action_menu/axis",
    "actionmenugrab": "action_menu/grab",
    "actionmenudrop": "action_menu/drop",
    # Drone
    "droneleftjoystick": "drone/left_joystick",
    "dronerightjoystick": "drone/right_joystick",
    "droneselflevelingmod": "drone/self_leveling_mod",
    "droneholdaltitudemod": "drone/hold_altitude_mod",
    "dronetogglefpv": "drone/toggle_fpv",
    "droneflip": "drone/flip",
    "dronetakepicture": "drone/take_picture",
    "dronetakephoto": "drone/take_picture",
    "dronecycleflightpreset": "drone/cycle_flight_preset",
    "dronetoggleselfleveling": "drone/toggle_self_leveling",
    "dronerespawn": "drone/respawn",
    "droneselectmicro": "drone/select_flight_preset_micro",
    "droneselectcinematic": "drone/select_flight_preset_cinematic",
    "droneselectracing": "drone/select_flight_preset_racing",
    "droneselectfreestyle": "drone/select_flight_preset_freestyle",
}

# Convenience commands that need a value / duration.
COMMANDS: dict[str, dict[str, Any]] = {
    "moveforward": {
        "action": "global/move",
        "type": "vector2",
        "value": [0.0, 1.0],
        "ms": 1000,
    },
    "movebackward": {
        "action": "global/move",
        "type": "vector2",
        "value": [0.0, -1.0],
        "ms": 1000,
    },
    "moveleft": {
        "action": "global/move",
        "type": "vector2",
        "value": [-1.0, 0.0],
        "ms": 1000,
    },
    "moveright": {
        "action": "global/move",
        "type": "vector2",
        "value": [1.0, 0.0],
        "ms": 1000,
    },
    "turnleft": {
        "action": "global/rotate",
        "type": "vector2",
        "value": [-1.0, 0.0],
        "ms": 500,
    },
    "turnright": {
        "action": "global/rotate",
        "type": "vector2",
        "value": [1.0, 0.0],
        "ms": 500,
    },
    "lookup": {
        "action": "global/rotate",
        "type": "vector2",
        "value": [0.0, 1.0],
        "ms": 500,
    },
    "lookdown": {
        "action": "global/rotate",
        "type": "vector2",
        "value": [0.0, -1.0],
        "ms": 500,
    },
    "grableft": {
        "action": "global/grab",
        "type": "press",
        "hand": "left",
        "ms": 500,
    },
    "grabright": {
        "action": "global/grab",
        "type": "press",
        "hand": "right",
        "ms": 500,
    },
    "interactleft": {
        "action": "global/interact",
        "type": "press",
        "hand": "left",
        "ms": 500,
    },
    "interactright": {
        "action": "global/interact",
        "type": "press",
        "hand": "right",
        "ms": 500,
    },
    "dropleft": {
        "action": "global/drop",
        "type": "press",
        "hand": "left",
    },
    "dropright": {
        "action": "global/drop",
        "type": "press",
        "hand": "right",
    },
    # Gesture shortcuts (Use Gesture / direct actions)
    "gestureneutralleft": {"action": "global/gesture_direct_neutral_left", "type": "press", "hand": "left"},
    "gesturefistleft": {"action": "global/gesture_direct_fist_left", "type": "press", "hand": "left"},
    "gestureopenleft": {"action": "global/gesture_direct_open_left", "type": "press", "hand": "left"},
    "gesturepeaceleft": {"action": "global/gesture_direct_peace_left", "type": "press", "hand": "left"},
    "gesturehornsleft": {"action": "global/gesture_direct_horns_left", "type": "press", "hand": "left"},
    "gesturefingergunleft": {"action": "global/gesture_direct_finger_gun_left", "type": "press", "hand": "left"},
    "gesturethumbsupleft": {"action": "global/gesture_direct_thumbs_up_left", "type": "press", "hand": "left"},
    "gesturepointleft": {"action": "global/gesture_direct_point_left", "type": "press", "hand": "left"},
    "gestureneutralright": {"action": "global/gesture_direct_neutral_right", "type": "press", "hand": "right"},
    "gesturefistright": {"action": "global/gesture_direct_fist_right", "type": "press", "hand": "right"},
    "gestureopenright": {"action": "global/gesture_direct_open_right", "type": "press", "hand": "right"},
    "gesturepeaceright": {"action": "global/gesture_direct_peace_right", "type": "press", "hand": "right"},
    "gesturehornsright": {"action": "global/gesture_direct_horns_right", "type": "press", "hand": "right"},
    "gesturefingergunright": {"action": "global/gesture_direct_finger_gun_right", "type": "press", "hand": "right"},
    "gesturethumbsupright": {"action": "global/gesture_direct_thumbs_up_right", "type": "press", "hand": "right"},
    "gesturepointright": {"action": "global/gesture_direct_point_right", "type": "press", "hand": "right"},
}


def normalize(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def resolve(command: str) -> dict[str, Any] | None:
    """Return a command spec for a VRChat alias, or None."""
    key = normalize(command)

    if key in COMMANDS:
        return dict(COMMANDS[key])

    if key in ALIASES:
        return {"action": ALIASES[key], "type": "auto"}

    # Also allow the normalized alias keys to match "global/mic" style.
    for alias, action in ALIASES.items():
        if normalize(alias) == key or normalize(action) == key:
            return {"action": action, "type": "auto"}

    return None
