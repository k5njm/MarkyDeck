#!/usr/bin/env python3
"""Unit tests for active-window raw gamepad passthrough in deck-input-mapper."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile

from evdev import ecodes as e

sys.dont_write_bytecode = True

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
import deck_passthrough as dp  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "deck_input_mapper", REPO_ROOT / "src" / "deck-input-mapper.py"
)
mapper_mod = importlib.util.module_from_spec(spec)
sys.modules["deck_input_mapper"] = mapper_mod
spec.loader.exec_module(mapper_mod)


class FakeUInput:
    def __init__(self):
        self.events: list[tuple[int, int, int]] = []
        self.syns: int = 0

    def write(self, etype: int, code: int, value: int) -> None:
        self.events.append((etype, code, value))

    def syn(self) -> None:
        self.syns += 1


def main() -> None:
    # 1. Default and custom class matching
    assert dp.load_passthrough_classes(path=pathlib.Path("/nonexistent"), env={}) == (
        "beni-deck", "open-syndicate", "gamescope"
    )
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "passthrough.json"
        cfg.write_text(json.dumps({"classes": ["Beni-Deck", "CustomApp*"]}), encoding="utf-8")
        cls = dp.load_passthrough_classes(path=cfg, env={})
        assert cls == ("beni-deck", "customapp*"), cls
        assert dp.matches_passthrough_class("beni-deck", cls)
        assert dp.matches_passthrough_class("com.nick.beni-deck", cls)
        assert dp.matches_passthrough_class("CustomAppGame", cls)
        assert not dp.matches_passthrough_class("foot", cls)

    # 2. Passthrough activation & raw stick/trigger/face/L4/R4 forwarding
    fake = FakeUInput()
    pt = dp.GamepadPassthrough(target_ui=fake)
    assert not pt.active
    assert not pt.should_forward(e.EV_ABS, e.ABS_X)

    assert pt.set_window_class("beni-deck") is True
    assert pt.active
    assert pt.should_forward(e.EV_ABS, e.ABS_X)
    assert pt.should_forward(e.EV_ABS, e.ABS_HAT2Y)  # LT analog
    assert pt.should_forward(e.EV_ABS, e.ABS_HAT2X)  # RT analog
    assert pt.should_forward(e.EV_KEY, e.BTN_SOUTH)
    assert pt.should_forward(e.EV_KEY, dp.BTN_GRIPL)  # L4
    assert pt.should_forward(e.EV_KEY, dp.BTN_GRIPR)  # R4

    pt.forward(e.EV_ABS, e.ABS_X, 16000)
    pt.forward(e.EV_ABS, e.ABS_HAT2Y, 24000)
    pt.forward(e.EV_ABS, e.ABS_HAT2X, 12000)
    pt.forward(e.EV_KEY, e.BTN_SOUTH, 1)
    pt.forward(e.EV_KEY, dp.BTN_GRIPL, 1)
    assert pt.sync() is True
    assert fake.events == [
        (e.EV_ABS, e.ABS_X, 16000),
        (e.EV_ABS, e.ABS_Z, 24000),
        (e.EV_ABS, e.ABS_RZ, 12000),
        (e.EV_KEY, e.BTN_SOUTH, 1),
        (e.EV_KEY, dp.BTN_GRIPL, 1),
    ], fake.events
    assert fake.syns == 1

    # 3. STEAM chords, QAM, Menu (voice PTT), and R5 (voice cmd) are NEVER swallowed
    assert not pt.should_forward(e.EV_KEY, e.BTN_MODE)    # STEAM
    assert not pt.should_forward(e.EV_KEY, 294)           # QAM
    assert not pt.should_forward(e.EV_KEY, e.BTN_START)   # Menu voice PTT
    assert not pt.should_forward(e.EV_KEY, dp.BTN_GRIPR2) # R5 voice cmd
    # And while STEAM is held or OSK is active, face/sticks do NOT pass through
    assert not pt.should_forward(e.EV_KEY, e.BTN_WEST, mode_held=True)
    assert not pt.should_forward(e.EV_ABS, e.ABS_X, mode_held=True)
    assert not pt.should_forward(e.EV_KEY, e.BTN_SOUTH, osk_active=True)

    # 4. Neutralize releases all held keys & zeroes all non-zero axes cleanly
    neut = pt.neutralize()
    assert (e.EV_KEY, e.BTN_SOUTH, 0) in neut
    assert (e.EV_KEY, dp.BTN_GRIPL, 0) in neut
    assert (e.EV_ABS, e.ABS_X, 0) in neut
    assert (e.EV_ABS, e.ABS_Z, 0) in neut
    assert (e.EV_ABS, e.ABS_RZ, 0) in neut
    assert pt.neutralize() == []  # idempotent

    # 5. Focus switch back to foot disables passthrough automatically
    assert pt.set_window_class("foot") is True
    assert not pt.active

    # 6. Manual toggle (STEAM+L3) overrides, then resets on next window switch
    assert pt.toggle_manual() is True
    assert pt.active
    assert pt.set_window_class("firefox") is True
    assert not pt.active

    # 7. Verify Mapper queues toggle-passthrough on STEAM+L3 and excludes virtual pad
    m = mapper_mod.Mapper(axis_ranges={e.ABS_X: (-32768, 32767), e.ABS_Y: (-32768, 32767)})
    m.translate(e.EV_KEY, e.BTN_MODE, 1, 1.0)
    m.translate(e.EV_KEY, e.BTN_THUMBL, 1, 1.1)
    m.translate(e.EV_KEY, e.BTN_THUMBL, 0, 1.2)
    m.translate(e.EV_KEY, e.BTN_MODE, 0, 1.3)
    assert "toggle-passthrough" in m.pending_actions, m.pending_actions
    assert "menu-apps" not in m.pending_actions

    class FakeDev:
        name = dp.VIRTUAL_GAMEPAD_NAME
    assert mapper_mod.is_steam_virtual_pad(FakeDev()) is True

    print("ALL PASSTHROUGH UNIT TESTS PASSED (7/7 groups)")


if __name__ == "__main__":
    main()
