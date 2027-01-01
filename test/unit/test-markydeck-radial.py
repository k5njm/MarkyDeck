#!/usr/bin/env python3
"""Unit tests for MarkyDeck left-trackpad 2D scroll, short-click, and radial menu."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile

from evdev import ecodes as e

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"

failures = 0


def check(label: str, got, want) -> None:
    global failures
    if got == want:
        print(f"ok   {label}")
    else:
        failures += 1
        print(f"FAIL {label}: got {got!r}, want {want!r}")


def load_script(name: str, path: pathlib.Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


class Recorder:
    def __init__(self) -> None:
        self.buzzed: list[str] = []

    def buzz(self, slot: str) -> bool:
        self.buzzed.append(slot)
        return True


mapper_mod = load_script("deck_input_mapper_radial_test", SRC / "deck-input-mapper.py")
radial_mod = load_script("markydeck_radial_test", SRC / "markydeck" / "markydeck-radial")

# --- 1. UInput declarations ---
check("REL_WHEEL declared in EMITTED_RELS", e.REL_WHEEL in mapper_mod.EMITTED_RELS, True)
check("REL_HWHEEL declared in EMITTED_RELS", e.REL_HWHEEL in mapper_mod.EMITTED_RELS, True)
check("BTN_MIDDLE declared in EMITTED_KEYS", e.BTN_MIDDLE in mapper_mod.EMITTED_KEYS, True)
check("BTN_LEFT declared in EMITTED_KEYS", e.BTN_LEFT in mapper_mod.EMITTED_KEYS, True)
check("KEY_LEFTCTRL declared in EMITTED_KEYS", e.KEY_LEFTCTRL in mapper_mod.EMITTED_KEYS, True)
check("KEY_LEFTALT declared in EMITTED_KEYS", e.KEY_LEFTALT in mapper_mod.EMITTED_KEYS, True)
check("KEY_Z declared in EMITTED_KEYS", e.KEY_Z in mapper_mod.EMITTED_KEYS, True)

# --- 2. Radial geometry & wire protocol (markydeck-radial) ---
check("center is Cancel (-1)", radial_mod.wedge_at(0.0, 0.0), -1)
check("inside deadzone is Cancel (-1)", radial_mod.wedge_at(0.15, 0.15), -1)
check("North = wedge 0 (Copy)", radial_mod.wedge_at(0.0, 0.8), 0)
check("NE = wedge 1 (Clear)", radial_mod.wedge_at(0.6, 0.6), 1)
check("wedge 1 default is Clear -> clear-textbox",
      radial_mod.DEFAULT_RADIAL_ITEMS[1], {"label": "Clear", "action": "clear-textbox"})
check("East = wedge 2 (Forward)", radial_mod.wedge_at(0.8, 0.0), 2)
check("SE = wedge 3 (Mid Click)", radial_mod.wedge_at(0.6, -0.6), 3)
check("South = wedge 4 (Paste)", radial_mod.wedge_at(0.0, -0.8), 4)
check("SW = wedge 5 (OSK)", radial_mod.wedge_at(-0.6, -0.6), 5)
check("West = wedge 6 (Back)", radial_mod.wedge_at(-0.8, 0.0), 6)
check("NW = wedge 7 (Undo)", radial_mod.wedge_at(-0.6, 0.6), 7)
check("mapper and overlay agree on default 8 wedges",
      mapper_mod.RADIAL_DEFAULT_ITEMS, radial_mod.DEFAULT_RADIAL_ITEMS)

line = radial_mod.format_state_line(3, 0.5, -0.5)
check("format/parse state line round-trips", radial_mod.parse_state_line(line), (3, 0.5, -0.5))
check("parse_state_line rejects garbage", radial_mod.parse_state_line("bogus"), None)

# --- 3. Custom JSON config + invalid fallback ---
with tempfile.TemporaryDirectory() as td:
    cfg = pathlib.Path(td) / "radial.json"
    cfg.write_text(json.dumps({
        "items": [
            {"label": "Term", "action": "launch-terminal"},
            {"label": "Find", "action": "key:ctrl+f"},
            {"label": "Shot", "action": "screenshot"},
            {"label": "Tabs", "action": "key:ctrl+tab"},
        ]
    }), encoding="utf-8")
    loaded_overlay = radial_mod.load_radial_items(cfg)
    loaded_mapper = mapper_mod.load_radial_items(cfg)
    check("custom radial.json loads identically in overlay and mapper",
          loaded_overlay, loaded_mapper)
    check("custom radial.json count is 4", len(loaded_mapper), 4)

    cfg.write_text("{not valid json", encoding="utf-8")
    check("broken radial.json falls back to defaults",
          len(radial_mod.load_radial_items(cfg)), 8)

# --- 4. Key combo parser ---
check("parse ctrl+shift+z",
      mapper_mod.parse_radial_key_combo("ctrl+shift+z"),
      [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_Z])
check("parse key sequence ctrl+a,backspace",
      mapper_mod.parse_radial_key_sequence("ctrl+a,backspace"),
      [[e.KEY_LEFTCTRL, e.KEY_A], [e.KEY_BACKSPACE]])
check("clear_textbox_sequence GUI uses Ctrl+A then Backspace",
      mapper_mod.clear_textbox_sequence(False),
      [[e.KEY_LEFTCTRL, e.KEY_A], [e.KEY_BACKSPACE]])
check("clear_textbox_sequence terminal uses Ctrl+E then Ctrl+U",
      mapper_mod.clear_textbox_sequence(True),
      [[e.KEY_LEFTCTRL, e.KEY_E], [e.KEY_LEFTCTRL, e.KEY_U]])
check("parse alt+left",
      mapper_mod.parse_radial_key_combo("alt+left"),
      [e.KEY_LEFTALT, e.KEY_LEFT])
check("invalid key combo returns None",
      mapper_mod.parse_radial_key_combo("ctrl+nope"), None)

# --- 5. Left trackpad 2D scroll ---
mm = mapper_mod.Mapper()
check("first vertical sample baselines with no scroll",
      mm.scroll_delta(e.ABS_HAT0Y, 0, 1.0), (0, 0))
check("sliding up emits positive REL_WHEEL (scroll up)",
      mm.scroll_delta(e.ABS_HAT0Y, 3500, 1.01), (0, 1))
check("sliding down emits negative REL_WHEEL (scroll down)",
      mm.scroll_delta(e.ABS_HAT0Y, -500, 1.02), (0, -1))
check("first horizontal sample baselines",
      mm.scroll_delta(e.ABS_HAT0X, 0, 1.03), (0, 0))
check("intermediate horizontal step accumulates without tripping jump clamp",
      (mm.scroll_delta(e.ABS_HAT0X, 2000, 1.035),
       mm.scroll_delta(e.ABS_HAT0X, 4200, 1.040)),
      ((0, 0), (0, 0)))
check("crossing SCROLL_DIVISOR_X across realistic samples emits positive REL_HWHEEL",
      mm.scroll_delta(e.ABS_HAT0X, 4700, 1.045), (1, 0))
check("discontinuous single-sample jump re-baselines silently",
      mm.scroll_delta(e.ABS_HAT0X, 20000, 1.048), (0, 0))
check("lift zeros both axes -> scroll_lifted() is True",
      (mm.scroll_delta(e.ABS_HAT0X, 0, 1.05),
       mm.scroll_delta(e.ABS_HAT0Y, 0, 1.05),
       mm.scroll_lifted()),
      ((0, 0), (0, 0), True))

# --- 6. Left trackpad short click vs hold radial ---
mm = mapper_mod.Mapper()
rec = Recorder()
mm.haptics = rec

# Short click (< LEFT_PAD_HOLD_SECS)
check("BTN_THUMB press arms hold and emits nothing yet",
      mm.translate(e.EV_KEY, e.BTN_THUMB, 1, 10.0), [])
check("next_deadline armed at press + LEFT_PAD_HOLD_SECS",
      mm.next_deadline(), 10.0 + mapper_mod.LEFT_PAD_HOLD_SECS)
check("scroll is suppressed while BTN_THUMB is pressed",
      mm.scroll_delta(e.ABS_HAT0Y, 10000, 10.05), (0, 0))
check("short release fires left-click press+release",
      mm.translate(e.EV_KEY, e.BTN_THUMB, 0, 10.10),
      [(e.BTN_LEFT, 1), (e.BTN_LEFT, 0)])
check("short click buzzes left pad once and queues no radial action",
      (rec.buzzed, mm.pending_actions, mm.next_deadline()),
      (["left"], [], None))

# Press-and-hold (>= LEFT_PAD_HOLD_SECS) -> radial menu
mm = mapper_mod.Mapper()
rec = Recorder()
mm.haptics = rec
mm.note_pad_sample(e.ABS_HAT0X, 0)
mm.note_pad_sample(e.ABS_HAT0Y, 0)
mm.translate(e.EV_KEY, e.BTN_THUMB, 1, 20.0)
check("before deadline due_radial is False", mm.due_radial(20.15), False)
check("at deadline due_radial opens radial menu", mm.due_radial(20.30), True)
check("radial_active is True, radial-show queued, buzzed once",
      (mm.radial_active, mm.pending_actions, rec.buzzed),
      (True, ["radial-show"], ["left"]))
mm.pending_actions.clear()
rec.buzzed.clear()

# Slide thumb to North (Copy = 0), then South (Paste = 4)
mm.radial_motion(e.ABS_HAT0X, 0)
mm.radial_motion(e.ABS_HAT0Y, 26000)
check("sliding North highlights wedge 0 and buzzes detent",
      (mm.radial_index, rec.buzzed), (0, ["left"]))
rec.buzzed.clear()
mm.radial_motion(e.ABS_HAT0Y, -26000)
check("sliding South highlights wedge 4 and buzzes detent",
      (mm.radial_index, rec.buzzed), (4, ["left"]))
rec.buzzed.clear()

# Release fires wedge 4
check("releasing BTN_THUMB on wedge 4 emits no direct key",
      mm.translate(e.EV_KEY, e.BTN_THUMB, 0, 20.80), [])
check("...hides radial, queues radial-fire:4, and buzzes confirm",
      (mm.radial_active, mm.pending_actions, rec.buzzed),
      (False, ["radial-hide", "radial-fire:4"], ["left"]))

# Hold + release in center deadzone cancels cleanly (no radial-fire)
mm = mapper_mod.Mapper()
mm.translate(e.EV_KEY, e.BTN_THUMB, 1, 30.0)
mm.due_radial(30.35)
mm.pending_actions.clear()
mm.radial_motion(e.ABS_HAT0X, 500)
mm.radial_motion(e.ABS_HAT0Y, 500)
mm.translate(e.EV_KEY, e.BTN_THUMB, 0, 30.60)
check("releasing in center cancels without firing any wedge",
      (mm.radial_active, mm.pending_actions), (False, ["radial-hide"]))

# stop_radial() aborts cleanly on ENODEV / OSK open
mm = mapper_mod.Mapper()
mm.translate(e.EV_KEY, e.BTN_THUMB, 1, 40.0)
mm.due_radial(40.35)
check("stop_radial reports was_active=True and clears state",
      (mm.stop_radial(), mm.radial_active, mm.left_pad_down, mm.next_deadline()),
      (True, False, False, None))

# pump_stdin test via real pipe
r_fd, w_fd = os.pipe()
try:
    os.set_blocking(r_fd, False)
    os.write(w_fd, b"active=2 x=0.9000 y=0.0000\n")
    st = {"active": -1, "x": 0.0, "y": 0.0}
    rem, drew, eof = radial_mod.pump_stdin(r_fd, b"", st)
    check("pump_stdin updates state and requests draw",
          (rem, drew, eof, st["active"]), (b"", True, False, 2))
    os.close(w_fd)
    w_fd = -1
    rem, drew, eof = radial_mod.pump_stdin(r_fd, b"", st)
    check("pump_stdin detects EOF cleanly", eof, True)
finally:
    os.close(r_fd)
    if w_fd >= 0:
        os.close(w_fd)

# spawn_radial_overlay uses real session_environ() and runs a child cleanly
with tempfile.TemporaryDirectory() as td:
    stub = pathlib.Path(td) / "stub.py"
    stub.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
    proc = mapper_mod.spawn_radial_overlay(str(stub))
    proc.stdin.write("active=0 x=0 y=1\n")
    proc.stdin.close()
    check("spawn_radial_overlay runs cleanly with session_environ()",
          proc.wait(timeout=3), 0)

if failures:
    print(f"\nFAILED — {failures} failure(s)")
    sys.exit(1)
print("\nALL markydeck radial & left-trackpad TESTS PASSED")
