#!/usr/bin/env python3
"""MarkyDeck Offline Voice Input Daemon (streaming Nemotron / offline Parakeet fallback).

Listens on $XDG_RUNTIME_DIR/markydeck-voice.sock for:
  ptt-down  — start Push-to-Talk dictation; quick triple-tap (<0.65s) toggles latch
  ptt-up    — stop PTT dictation, flush remaining text, type via wtype
  cmd-down  — open cheat sheet + start OS Voice Command recording (R5)
  cmd-up    — quick tap (<0.30s) pins/toggles cheat sheet; hold executes command
  toggle    — toggle latched dictation
  status    — returns idle | recording | latched | command
  mode      — returns streaming | offline

Engine selection (MARKYDECK_VOICE_MODE):
  auto      — use streaming OnlineRecognizer if the streaming model dir exists,
              otherwise fall back cleanly to offline Parakeet TDT v3 (default)
  streaming — require streaming OnlineRecognizer (Nemotron Speech Streaming 0.6B)
  offline   — force legacy offline OfflineRecognizer (Parakeet TDT 0.6B v3)

Also writes idle | recording | transcribing to $XDG_RUNTIME_DIR/voxtype/state
so Omarchy's native top-bar dictation indicator lights up automatically.
"""
from __future__ import annotations

import atexit
import fcntl
import os
import pathlib
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import wave

UID = os.getuid()
RUNTIME_DIR = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{UID}"))
SOCK_PATH = str(RUNTIME_DIR / "markydeck-voice.sock")
WAV_PATH = str(RUNTIME_DIR / "markydeck-voice.wav")
VOXTYPE_STATE = RUNTIME_DIR / "voxtype" / "state"

DEFAULT_OFFLINE_MODEL_DIR = (
    pathlib.Path.home()
    / ".local/share/markydeck-voice/models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
)
DEFAULT_STREAMING_MODEL_DIR = (
    pathlib.Path.home()
    / ".local/share/markydeck-voice/models/sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25"
)

MODEL_DIR = pathlib.Path(
    os.environ.get("MARKYDECK_VOICE_MODEL_DIR", str(DEFAULT_OFFLINE_MODEL_DIR))
)
STREAMING_MODEL_DIR = pathlib.Path(
    os.environ.get("MARKYDECK_VOICE_STREAMING_MODEL_DIR", str(DEFAULT_STREAMING_MODEL_DIR))
)

SAMPLE_RATE = 16000
PCM_CHUNK_BYTES = int(SAMPLE_RATE * 0.10) * 2  # 100ms of mono s16le PCM
TAIL_SILENCE_SEC = 0.60
MIN_STREAM_EMIT_SEC = 0.30
NO_PREFIX_SPACE_CHARS = set(" \t\n.,!?;:)]}'\"")

# Linux uinput constants (x86_64 kernel ABI)
_UI_SET_EVBIT = 0x40045564
_UI_SET_KEYBIT = 0x40045565
_UI_DEV_SETUP = 0x405C5503
_UI_DEV_CREATE = 0x5501
_UI_DEV_DESTROY = 0x5502
_EV_SYN = 0x00
_SYN_REPORT = 0x00
_EV_KEY = 0x01
_KEY_LEFTSHIFT = 42

# US QWERTY ASCII -> (evdev keycode, needs_shift)
_US_UNSHIFTED: dict[str, int] = {
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "-": 12, "=": 13, "[": 26, "]": 27, "\\": 43, ";": 39, "'": 40, "`": 41,
    ",": 51, ".": 52, "/": 53, " ": 57, "\n": 28,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
}
_US_SHIFTED: dict[str, int] = {
    "!": 2, "@": 3, "#": 4, "$": 5, "%": 6, "^": 7, "&": 8, "*": 9, "(": 10, ")": 11,
    "_": 12, "+": 13, "{": 26, "}": 27, "|": 43, ":": 39, '"': 40, "~": 41,
    "<": 51, ">": 52, "?": 53,
    **{ch.upper(): code for ch, code in _US_UNSHIFTED.items() if "a" <= ch <= "z"},
}


def ascii_to_key(ch: str) -> tuple[int, bool] | None:
    """Map an ASCII character to (linux_keycode, needs_shift), or None if unmapped."""
    if ch in _US_UNSHIFTED:
        return _US_UNSHIFTED[ch], False
    if ch in _US_SHIFTED:
        return _US_SHIFTED[ch], True
    return None


class UInputTyper:
    """Persistent kernel /dev/uinput virtual keyboard for glitch-free Wayland typing.

    Avoids wtype's per-invocation zwp_virtual_keyboard_v1 XKB keymap churn, which
    races in native-Wayland Chromium/Teams during rapid streaming chunks and causes
    stray shortcuts/scrolling. Falls back to wtype only for non-ASCII characters.
    """

    def __init__(self, key_delay_s: float = 0.003, fallback_fn=None) -> None:
        self._delay = key_delay_s
        self._fallback = fallback_fn
        self._lock = threading.Lock()
        self._fd: int | None = None

        fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, _UI_SET_EVBIT, _EV_KEY)
            all_codes = set(_US_UNSHIFTED.values()) | {_KEY_LEFTSHIFT}
            for code in sorted(all_codes):
                fcntl.ioctl(fd, _UI_SET_KEYBIT, code)
            setup = struct.pack("HHHH80sI", 0x03, 0x1D6B, 0x0104, 1, b"markydeck-voice-keyboard", 0)
            fcntl.ioctl(fd, _UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, _UI_DEV_CREATE)
        except Exception:
            os.close(fd)
            raise
        self._fd = fd
        # Brief pause so libinput/Hyprland registers the virtual keyboard before first use.
        time.sleep(0.20)

    def _emit(self, ev_type: int, code: int, value: int) -> None:
        assert self._fd is not None
        os.write(self._fd, struct.pack("llHHi", 0, 0, ev_type, code, value))

    def _key(self, code: int, pressed: int) -> None:
        self._emit(_EV_KEY, code, pressed)
        self._emit(_EV_SYN, _SYN_REPORT, 0)

    def type_text(self, text: str) -> None:
        if not text or self._fd is None:
            return
        with self._lock:
            for ch in text:
                if ord(ch) < 0x20 and ch != "\n":
                    continue
                mapped = ascii_to_key(ch)
                if mapped is None:
                    if self._fallback is not None:
                        self._fallback(ch)
                    continue
                code, shifted = mapped
                if shifted:
                    self._key(_KEY_LEFTSHIFT, 1)
                    time.sleep(self._delay)
                try:
                    self._key(code, 1)
                    time.sleep(self._delay)
                    self._key(code, 0)
                    time.sleep(self._delay)
                finally:
                    if shifted:
                        self._key(_KEY_LEFTSHIFT, 0)
                        time.sleep(self._delay)

    def close(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                fcntl.ioctl(fd, _UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def _model_ready(model_dir: pathlib.Path) -> bool:
    return (
        (model_dir / "encoder.int8.onnx").is_file()
        and (model_dir / "decoder.int8.onnx").is_file()
        and (model_dir / "joiner.int8.onnx").is_file()
        and (model_dir / "tokens.txt").is_file()
    )


def resolve_voice_mode(
    requested: str | None = None,
    streaming_dir: pathlib.Path | None = None,
    offline_dir: pathlib.Path | None = None,
) -> tuple[str, pathlib.Path]:
    """Return ('streaming' | 'offline', model_dir) with safe fallback."""
    mode = (requested if requested is not None else os.environ.get("MARKYDECK_VOICE_MODE", "auto")).strip().lower()
    s_dir = streaming_dir if streaming_dir is not None else STREAMING_MODEL_DIR
    o_dir = offline_dir if offline_dir is not None else MODEL_DIR

    if mode == "offline":
        return "offline", o_dir
    if mode == "streaming":
        if _model_ready(s_dir):
            return "streaming", s_dir
        raise FileNotFoundError(f"Streaming model not found at {s_dir}")
    # auto: prefer streaming when installed, fall back cleanly to offline
    if _model_ready(s_dir):
        return "streaming", s_dir
    return "offline", o_dir


class StreamingTextEmitter:
    """Word-boundary append-only delta emitter for monotonic streaming ASR.

    Holds back characters after the last whitespace boundary until the next
    space arrives (avoiding typing partial subwords like 'count' before 'ry'
    or separating trailing punctuation from its word), then flushes the tail
    on silence endpoint or release. Never emits backspaces.
    """

    def __init__(self) -> None:
        self._seg_emitted: str = ""
        self._needs_space: bool = False
        self.full_text_parts: list[str] = []

    @property
    def has_emitted(self) -> bool:
        return bool(self.full_text_parts)

    @property
    def full_text(self) -> str:
        return "".join(self.full_text_parts).strip()

    @staticmethod
    def _normalize_result(raw: str) -> str:
        return raw.lstrip()

    @staticmethod
    def _safe_word_prefix(text: str) -> str:
        """Commit up to (not including) the last whitespace boundary."""
        idx = text.rfind(" ")
        if idx <= 0:
            return ""
        return text[:idx]

    def _emit_delta(self, target: str) -> str:
        if not target or target == self._seg_emitted:
            return ""
        if target.startswith(self._seg_emitted):
            delta = target[len(self._seg_emitted):]
        else:
            # Defensive fallback if a stream ever diverges: never resend prefix.
            prefix_len = 0
            limit = min(len(target), len(self._seg_emitted))
            while prefix_len < limit and target[prefix_len] == self._seg_emitted[prefix_len]:
                prefix_len += 1
            delta = target[prefix_len:]
            if not delta:
                return ""
        self._seg_emitted = target
        if not delta:
            return ""
        if self._needs_space and delta[0] not in NO_PREFIX_SPACE_CHARS:
            out = " " + delta
        else:
            out = delta
        self._needs_space = False
        self.full_text_parts.append(out)
        return out

    def update(self, raw_result: str) -> str:
        """Return newly committed whole-word text to type, or ''."""
        text = self._normalize_result(raw_result)
        prefix = self._safe_word_prefix(text)
        if not prefix:
            return ""
        return self._emit_delta(prefix)

    def flush_segment(self, raw_result: str) -> str:
        """Flush remaining held characters at segment end and reset segment state."""
        text = self._normalize_result(raw_result).rstrip()
        out = self._emit_delta(text) if text else ""
        if self._seg_emitted:
            self._needs_space = True
        self._seg_emitted = ""
        return out

    def finish(self, raw_result: str, trailing_space: bool = True) -> str:
        """Flush remaining characters at session end, optionally appending one trailing space."""
        out = self.flush_segment(raw_result)
        if trailing_space and self.has_emitted:
            last_piece = out or self.full_text_parts[-1]
            if last_piece and not last_piece[-1].isspace():
                out += " "
        return out


class StreamingSession:
    """Manages one live pw-record -> OnlineRecognizer streaming session."""

    def __init__(
        self,
        recognizer,
        mode: str,
        live_type: bool,
        min_emit_sec: float,
        type_fn,
        env: dict[str, str],
    ) -> None:
        self.recognizer = recognizer
        self.mode = mode
        self.live_type = live_type
        self.min_emit_sec = min_emit_sec
        self.type_fn = type_fn
        self.env = env

        self.started = time.monotonic()
        self.cancelled = False
        self.emitter = StreamingTextEmitter()
        self.command_segments: list[str] = []
        self.error: Exception | None = None
        self.tail_ms: int = 0
        self.bytes_read: int = 0

        self.proc = subprocess.Popen(
            [
                "pw-record",
                "--raw",
                f"--rate={SAMPLE_RATE}",
                "--channels=1",
                "--format=s16",
                "--latency=100ms",
                "-",
            ],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def is_recording(self) -> bool:
        return self.proc.poll() is None

    def _run(self) -> None:
        import numpy as np

        stream = self.recognizer.create_stream()
        carry = b""
        stdout = self.proc.stdout
        assert stdout is not None

        try:
            while True:
                chunk = stdout.read(PCM_CHUNK_BYTES)
                if not chunk:
                    break
                if self.cancelled:
                    continue
                self.bytes_read += len(chunk)
                if carry:
                    chunk = carry + chunk
                    carry = b""
                if len(chunk) & 1:
                    carry = chunk[-1:]
                    chunk = chunk[:-1]
                if not chunk:
                    continue

                samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                stream.accept_waveform(SAMPLE_RATE, samples)
                while self.recognizer.is_ready(stream):
                    self.recognizer.decode_stream(stream)

                cur = self.recognizer.get_result(stream)
                elapsed = time.monotonic() - self.started

                if self.live_type and elapsed >= self.min_emit_sec:
                    delta = self.emitter.update(cur)
                    if delta:
                        self.type_fn(delta)

                if self.recognizer.is_endpoint(stream):
                    if self.live_type and elapsed >= self.min_emit_sec:
                        delta = self.emitter.flush_segment(cur)
                        if delta:
                            self.type_fn(delta)
                    elif not self.live_type:
                        seg = cur.strip()
                        if seg:
                            self.command_segments.append(seg)
                    self.recognizer.reset(stream)

            if self.cancelled:
                return

            # Drain final lookahead chunk with tail silence + input_finished()
            t_tail = time.monotonic()
            tail = np.zeros(int(SAMPLE_RATE * TAIL_SILENCE_SEC), dtype=np.float32)
            stream.accept_waveform(SAMPLE_RATE, tail)
            stream.input_finished()
            while self.recognizer.is_ready(stream):
                self.recognizer.decode_stream(stream)
            final_cur = self.recognizer.get_result(stream)

            if self.live_type:
                delta = self.emitter.finish(final_cur, trailing_space=True)
                if delta:
                    self.type_fn(delta)
            else:
                seg = final_cur.strip()
                if seg:
                    self.command_segments.append(seg)
            self.tail_ms = int((time.monotonic() - t_tail) * 1000)
        except Exception as exc:
            self.error = exc
        finally:
            try:
                stdout.close()
            except Exception:
                pass

    def stop(self, cancel: bool = False) -> str:
        if cancel:
            self.cancelled = True
        try:
            self.proc.send_signal(signal.SIGINT)
            self.proc.wait(timeout=1.5)
        except Exception:
            try:
                self.proc.kill()
                self.proc.wait(timeout=1.0)
            except Exception:
                pass
        self.thread.join(timeout=10.0)
        if self.live_type:
            return self.emitter.full_text
        return " ".join(self.command_segments).strip()


def wayland_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", str(RUNTIME_DIR))
    if "WAYLAND_DISPLAY" not in env:
        for p in sorted(RUNTIME_DIR.glob("wayland-*")):
            if not p.name.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = p.name
                break
    return env


def set_voxtype_state(state: str) -> None:
    try:
        VOXTYPE_STATE.parent.mkdir(parents=True, exist_ok=True)
        VOXTYPE_STATE.write_text(state)
    except Exception:
        pass


_notify_lock = threading.Lock()
_notify_id = 0


def _send_notify(title: str, body: str, urgency: str, timeout_ms: int, replace: bool) -> None:
    global _notify_id
    with _notify_lock:
        try:
            omarchy_notify = shutil.which("omarchy-notification-send")
            if omarchy_notify:
                cmd = [
                    omarchy_notify,
                    "-g", "󰍬",
                    "-u", urgency,
                    "-t", str(timeout_ms),
                    "--transient",
                    "-p",
                ]
                if replace and _notify_id > 0:
                    cmd.extend(["-r", str(_notify_id)])
                cmd.extend([title, body])
            else:
                cmd = [
                    "notify-send",
                    "-a", "MarkyDeck Voice",
                    "-u", urgency,
                    "-t", str(timeout_ms),
                    "-h", "boolean:transient:true",
                    "-p",
                ]
                if replace and _notify_id > 0:
                    cmd.extend(["-r", str(_notify_id)])
                cmd.extend([title, body])
            res = subprocess.run(
                cmd,
                env=wayland_env(),
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            out = (res.stdout or "").strip().splitlines()
            if out and out[-1].strip().isdigit():
                _notify_id = int(out[-1].strip())
        except Exception:
            pass


def notify(
    title: str,
    body: str = "",
    urgency: str = "low",
    timeout_ms: int = 5000,
    replace: bool = True,
) -> None:
    threading.Thread(
        target=_send_notify,
        args=(title, body, urgency, timeout_ms, replace),
        daemon=True,
    ).start()


def main() -> int:
    import numpy as np
    import sherpa_onnx

    engine_mode, active_model_dir = resolve_voice_mode()
    num_threads = int(os.environ.get("MARKYDECK_VOICE_THREADS", "4"))
    t0 = time.monotonic()

    if engine_mode == "streaming":
        print(
            f"markydeck-voice: loading streaming model ({active_model_dir.name})...",
            flush=True,
        )
        recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            encoder=str(active_model_dir / "encoder.int8.onnx"),
            decoder=str(active_model_dir / "decoder.int8.onnx"),
            joiner=str(active_model_dir / "joiner.int8.onnx"),
            tokens=str(active_model_dir / "tokens.txt"),
            num_threads=num_threads,
            decoding_method="greedy_search",
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=3.0,
            rule2_min_trailing_silence=1.8,
            rule3_min_utterance_length=25.0,
        )
    else:
        print(
            f"markydeck-voice: loading offline model ({active_model_dir.name})...",
            flush=True,
        )
        recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(active_model_dir / "encoder.int8.onnx"),
            decoder=str(active_model_dir / "decoder.int8.onnx"),
            joiner=str(active_model_dir / "joiner.int8.onnx"),
            tokens=str(active_model_dir / "tokens.txt"),
            num_threads=num_threads,
            model_type="nemo_transducer",
        )
    print(
        f"markydeck-voice: {engine_mode} model ready in {time.monotonic() - t0:.2f}s",
        flush=True,
    )
    set_voxtype_state("idle")

    rec_proc: subprocess.Popen | None = None
    stream_session: StreamingSession | None = None
    rec_started = 0.0
    rec_mode = "ptt"
    cmd_cheatsheet_was_open = False
    latched = False
    tap_times: list[float] = []

    def is_active_recording() -> bool:
        if stream_session is not None:
            return stream_session.is_recording()
        return rec_proc is not None and rec_proc.poll() is None

    def _wtype_fallback(text: str) -> None:
        if not text:
            return
        subprocess.run(["wtype", "-d", "4", "--", text], env=wayland_env(), check=False)

    typer_pref = os.environ.get("MARKYDECK_VOICE_TYPER", "auto").strip().lower()
    uinput_typer: UInputTyper | None = None
    if typer_pref != "wtype":
        try:
            uinput_typer = UInputTyper(fallback_fn=_wtype_fallback)
            atexit.register(uinput_typer.close)
        except Exception as exc:
            print(f"markydeck-voice: uinput unavailable ({exc}), falling back to wtype", file=sys.stderr, flush=True)
            uinput_typer = None
    typer_name = "uinput" if uinput_typer is not None else "wtype"

    def type_text(text: str) -> None:
        if not text:
            return
        if uinput_typer is not None:
            uinput_typer.type_text(text)
        else:
            _wtype_fallback(text)

    def resolve_helper(name: str) -> str | None:
        for d in (os.path.expanduser("~/.local/bin"), "/usr/local/bin"):
            cand = os.path.join(d, name)
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        return shutil.which(name)

    def cheatsheet_ctl(verb: str) -> bool:
        sheet = resolve_helper("markydeck-cheatsheet")
        if not sheet:
            return False
        res = subprocess.run(
            [sheet, verb],
            env=wayland_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return res.returncode == 0

    def show_osd(icon: str, msg: str, duration_ms: int = 1500) -> None:
        osd = shutil.which("omarchy-osd")
        if not osd:
            return
        try:
            subprocess.Popen(
                [osd, "-i", icon, "-m", msg, "-d", str(duration_ms)],
                env=wayland_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass

    def start_recording(mode: str = "ptt") -> None:
        nonlocal rec_proc, stream_session, rec_started, rec_mode
        if is_active_recording():
            return
        rec_started = time.monotonic()
        rec_mode = mode

        if engine_mode == "streaming":
            live_type = mode != "command"
            min_emit = MIN_STREAM_EMIT_SEC if mode == "ptt" else 0.0
            stream_session = StreamingSession(
                recognizer=recognizer,
                mode=mode,
                live_type=live_type,
                min_emit_sec=min_emit,
                type_fn=type_text,
                env=wayland_env(),
            )
        else:
            try:
                os.unlink(WAV_PATH)
            except FileNotFoundError:
                pass
            rec_proc = subprocess.Popen(
                ["pw-record", "--rate=16000", "--channels=1", "--format=s16", WAV_PATH],
                env=wayland_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        set_voxtype_state("recording")
        if mode == "command":
            show_osd("󰍬", "Listening for command...", duration_ms=6000)
        elif engine_mode == "streaming":
            label = (
                "Streaming (LATCHED — press ☰ to stop)"
                if mode == "latch"
                else "Streaming (release ☰ to finish)"
            )
            notify("Voice Input", label, timeout_ms=15000 if mode == "latch" else 10000, replace=False)
        else:
            label = (
                "Listening (LATCHED — press ☰ to stop)"
                if mode == "latch"
                else "Listening (release ☰ to type)"
            )
            notify("Voice Input", label, timeout_ms=15000 if mode == "latch" else 10000, replace=False)

    def _stop_streaming() -> None:
        nonlocal stream_session
        session = stream_session
        if session is None:
            return
        mode = rec_mode
        stream_session = None
        dur = time.monotonic() - rec_started

        if mode == "command":
            if dur < 0.30:
                session.stop(cancel=True)
                set_voxtype_state("idle")
                if cmd_cheatsheet_was_open:
                    cheatsheet_ctl("close")
                return
            # Close the overlay BEFORE executing so Hyprland restores app focus.
            cheatsheet_ctl("close")
            set_voxtype_state("transcribing")
            try:
                text = session.stop(cancel=False)
                if session.error is not None:
                    raise session.error
                if text:
                    router = resolve_helper("markydeck-voice-router")
                    if router:
                        subprocess.run([router, text], env=wayland_env(), check=False)
                    else:
                        notify("Voice Command", "markydeck-voice-router not installed", urgency="normal", timeout_ms=2500)
                else:
                    show_osd("󰋗", "No speech detected", duration_ms=1200)
            except Exception as exc:
                print(f"markydeck-voice: command error: {exc}", file=sys.stderr, flush=True)
                notify("Voice Command Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
            finally:
                set_voxtype_state("idle")
            return

        if dur < 0.25 and not session.emitter.has_emitted:
            session.stop(cancel=True)
            set_voxtype_state("idle")
            notify("Voice Input", "Cancelled (too short)", timeout_ms=1000)
            return

        set_voxtype_state("transcribing")
        try:
            text = session.stop(cancel=False)
            if session.error is not None:
                raise session.error
            if text:
                preview = text if len(text) <= 60 else text[:57] + "..."
                notify(f"Streamed ({session.tail_ms}ms tail)", preview, timeout_ms=2000)
            else:
                notify("Voice Input", "No speech detected", timeout_ms=1200)
        except Exception as exc:
            print(f"markydeck-voice: streaming error: {exc}", file=sys.stderr, flush=True)
            notify("Voice Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
        finally:
            set_voxtype_state("idle")

    def _stop_offline() -> None:
        nonlocal rec_proc
        if rec_proc is None:
            return
        proc = rec_proc
        mode = rec_mode
        rec_proc = None
        dur = time.monotonic() - rec_started
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=2)
        except Exception:
            proc.kill()

        if mode == "command":
            # Quick tap (<0.30s): toggle/pin cheat sheet without running a voice command.
            if dur < 0.30:
                set_voxtype_state("idle")
                if cmd_cheatsheet_was_open:
                    cheatsheet_ctl("close")
                return
            # Command hold: close the overlay BEFORE transcription so Hyprland
            # restores focus to the underlying app before the command executes.
            cheatsheet_ctl("close")
            if not os.path.exists(WAV_PATH) or os.path.getsize(WAV_PATH) < 1000:
                set_voxtype_state("idle")
                show_osd("󰋗", "No speech detected", duration_ms=1200)
                return
            set_voxtype_state("transcribing")
            try:
                with wave.open(WAV_PATH, "rb") as w:
                    sr = w.getframerate()
                    raw = w.readframes(w.getnframes())
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                stream = recognizer.create_stream()
                stream.accept_waveform(sr, samples)
                recognizer.decode_stream(stream)
                text = stream.result.text.strip()
                if text:
                    router = resolve_helper("markydeck-voice-router")
                    if router:
                        subprocess.run([router, text], env=wayland_env(), check=False)
                    else:
                        notify("Voice Command", "markydeck-voice-router not installed", urgency="normal", timeout_ms=2500)
                else:
                    show_osd("󰋗", "No speech detected", duration_ms=1200)
            except Exception as exc:
                print(f"markydeck-voice: command error: {exc}", file=sys.stderr, flush=True)
                notify("Voice Command Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
            finally:
                set_voxtype_state("idle")
            return

        if dur < 0.25 or not os.path.exists(WAV_PATH) or os.path.getsize(WAV_PATH) < 1000:
            set_voxtype_state("idle")
            notify("Voice Input", "Cancelled (too short)", timeout_ms=1000)
            return
        set_voxtype_state("transcribing")
        try:
            with wave.open(WAV_PATH, "rb") as w:
                sr = w.getframerate()
                raw = w.readframes(w.getnframes())
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            t1 = time.monotonic()
            stream = recognizer.create_stream()
            stream.accept_waveform(sr, samples)
            recognizer.decode_stream(stream)
            text = stream.result.text.strip()
            ms = int((time.monotonic() - t1) * 1000)
            if text:
                type_text(text + " ")
                preview = text if len(text) <= 60 else text[:57] + "..."
                notify(f"Typed ({ms}ms)", preview, timeout_ms=2000)
            else:
                notify("Voice Input", "No speech detected", timeout_ms=1200)
        except Exception as exc:
            print(f"markydeck-voice: error: {exc}", file=sys.stderr, flush=True)
            notify("Voice Error", str(exc)[:80], urgency="normal", timeout_ms=3000)
        finally:
            set_voxtype_state("idle")

    def stop_and_transcribe() -> None:
        if engine_mode == "streaming":
            _stop_streaming()
        else:
            _stop_offline()

    if os.path.exists(SOCK_PATH):
        os.unlink(SOCK_PATH)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_PATH)
    srv.listen(8)
    print(f"markydeck-voice: listening on {SOCK_PATH} (mode={engine_mode}, typer={typer_name})", flush=True)

    while True:
        conn, _ = srv.accept()
        with conn:
            cmd = conn.recv(128).decode(errors="ignore").strip()
            now = time.monotonic()
            if cmd == "ptt-down":
                tap_times[:] = [t for t in tap_times if now - t < 0.65]
                tap_times.append(now)
                if len(tap_times) >= 3:
                    tap_times.clear()
                    latched = not latched
                    if latched:
                        start_recording("latch")
                    else:
                        stop_and_transcribe()
                elif latched:
                    latched = False
                    stop_and_transcribe()
                else:
                    start_recording("ptt")
            elif cmd == "ptt-up":
                if not latched and rec_mode != "command":
                    stop_and_transcribe()
            elif cmd == "cmd-down":
                cmd_cheatsheet_was_open = cheatsheet_ctl("is-open")
                if not cmd_cheatsheet_was_open:
                    cheatsheet_ctl("open")
                start_recording("command")
            elif cmd == "cmd-up":
                if rec_mode == "command":
                    stop_and_transcribe()
            elif cmd == "toggle":
                if is_active_recording():
                    latched = False
                    stop_and_transcribe()
                else:
                    latched = True
                    start_recording("latch")
            elif cmd == "status":
                active = stream_session is not None or rec_proc is not None
                state = "latched" if latched else (rec_mode if active else "idle")
                conn.sendall(state.encode())
            elif cmd == "mode":
                conn.sendall(engine_mode.encode())


if __name__ == "__main__":
    raise SystemExit(main())
