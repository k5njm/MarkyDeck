#!/usr/bin/env python3
"""Unit tests for streaming text emission and mode fallback in markydeck-voice-daemon.py."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DAEMON_PATH = REPO_ROOT / "src" / "markydeck" / "markydeck-voice-daemon.py"

spec = importlib.util.spec_from_file_location("markydeck_voice_daemon", DAEMON_PATH)
assert spec is not None and spec.loader is not None
daemon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(daemon)

FAILURES = 0


def check(name: str, got, want) -> None:
    global FAILURES
    if got == want:
        print(f"ok   {name}")
    else:
        FAILURES += 1
        print(f"FAIL {name}: got {got!r}, want {want!r}")


# 1. Realistic Nemotron incremental streaming sequence (subword splits + punctuation)
em = daemon.StreamingTextEmitter()
chunks = [
    "Ask not what your count",
    "Ask not what your country can do for",
    "Ask not what your country can do for you",
    "Ask not what your country can do for you. Ask what you can do",
    "Ask not what your country can do for you. Ask what you can do for your count",
]
emitted = [em.update(c) for c in chunks]
emitted.append(
    em.flush_segment(
        "Ask not what your country can do for you. Ask what you can do for your country"
    )
)
check(
    "incremental deltas hold back incomplete trailing word",
    emitted,
    [
        "Ask not what your",
        " country can do",
        " for",
        " you. Ask what you can",
        " do for your",
        " country",
    ],
)
check(
    "concatenated deltas equal full sentence cleanly",
    "".join(emitted),
    "Ask not what your country can do for you. Ask what you can do for your country",
)
check("full_text matches", em.full_text, "".join(emitted))

# 2. Single-word utterance (no spaces until release flush)
em2 = daemon.StreamingTextEmitter()
check("single word held during update", em2.update("Hello"), "")
check("single word emitted on flush", em2.flush_segment("Hello"), "Hello")
check("single word full_text", em2.full_text, "Hello")

# 3. Multi-segment endpoint reset (latched mode with pauses)
em3 = daemon.StreamingTextEmitter()
parts = [
    em3.update("First sentence here"),
    em3.flush_segment("First sentence here."),
    em3.update("Second sentence starts"),
    em3.flush_segment("Second sentence starts now."),
]
check(
    "multi-segment joins cleanly with single space",
    "".join(parts),
    "First sentence here. Second sentence starts now.",
)
check("multi-segment individual chunks", parts, ["First sentence", " here.", " Second sentence", " starts now."])

# 4. Leading whitespace from model is normalized without stray leading spaces
em4 = daemon.StreamingTextEmitter()
check("leading space stripped", em4.update("  Hello world"), "Hello")
check("flush completes cleanly", em4.flush_segment("  Hello world"), " world")

# 5. Empty flush doesn't inject stray spaces into next segment
em5 = daemon.StreamingTextEmitter()
check("empty flush produces nothing", em5.flush_segment(""), "")
check("next segment after empty flush has no leading space", em5.flush_segment("Ready"), "Ready")

# 5b. Session finish appends exactly one trailing space for consecutive PTT holds
em6 = daemon.StreamingTextEmitter()
p1 = em6.update("Latency is okay")
p2 = em6.finish("Latency is okay")
check("finish appends single trailing space", p1 + p2, "Latency is okay ")
check("full_text omits trailing space for clean toast", em6.full_text, "Latency is okay")

em7 = daemon.StreamingTextEmitter()
q1 = em7.update("First sentence.")
q2 = em7.flush_segment("First sentence.")
q3 = em7.finish("")
check("finish after endpoint flush still adds one trailing space", q1 + q2 + q3, "First sentence. ")

em8 = daemon.StreamingTextEmitter()
check("finish with no speech emits nothing (no stray space)", em8.finish(""), "")

# 6. Mode resolution & safe fallback
with tempfile.TemporaryDirectory() as tmp:
    base = pathlib.Path(tmp)
    s_dir = base / "streaming"
    o_dir = base / "offline"
    o_dir.mkdir()
    for fname in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (o_dir / fname).write_bytes(b"x")

    # Auto falls back to offline when streaming model is absent
    check("auto falls back to offline", daemon.resolve_voice_mode("auto", s_dir, o_dir), ("offline", o_dir))

    # Explicit streaming raises when missing
    raised = False
    try:
        daemon.resolve_voice_mode("streaming", s_dir, o_dir)
    except FileNotFoundError:
        raised = True
    check("explicit streaming fails loudly if missing", raised, True)

    # Once streaming model files exist, auto picks streaming and offline still forces offline
    s_dir.mkdir()
    for fname in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (s_dir / fname).write_bytes(b"x")

    check("auto selects streaming when present", daemon.resolve_voice_mode("auto", s_dir, o_dir), ("streaming", s_dir))
    check("offline forces offline even when streaming exists", daemon.resolve_voice_mode("offline", s_dir, o_dir), ("offline", o_dir))

# 7. US QWERTY uinput keycode mapping
check("lowercase a unshifted", daemon.ascii_to_key("a"), (30, False))
check("uppercase A shifted", daemon.ascii_to_key("A"), (30, True))
check("space unshifted", daemon.ascii_to_key(" "), (57, False))
check("period unshifted", daemon.ascii_to_key("."), (52, False))
check("question mark shifted slash", daemon.ascii_to_key("?"), (53, True))
check("non-ASCII returns None for wtype fallback", daemon.ascii_to_key("é"), None)

if FAILURES:
    print(f"\n{FAILURES} test(s) failed")
    sys.exit(1)
print("\nAll markydeck-voice-daemon unit tests passed!")
