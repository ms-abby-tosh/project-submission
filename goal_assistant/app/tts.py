"""Text-to-speech (Milestone 3; Checkpoint 1.1 "later additions: ... text-to-speech
output"). Offline: Piper, a small local neural voice, writing .wav files (this
workstation has no audio device; play them with any media player).

Replaceable, like the LLM (master spec: "replaceable LLM/STT/TTS interfaces"):
anything with speak(text, path) works; tests use FakeTTS.

Privacy: a household shares one computer, and a spoken briefing contains
someone's tasks. So each session's audio goes in its OWN folder, which is
deleted as soon as the user switches or says bye (VoiceOut.follow).
"""

import re
import shutil
import wave
from pathlib import Path
from typing import Protocol

BASE = Path(__file__).resolve().parent.parent
VOICE = BASE / "voices" / "en_US-lessac-medium.onnx"
SPEECH_DIR = BASE / "speech"


class TTS(Protocol):
    def speak(self, text: str, path: Path) -> Path: ...


class PiperTTS:
    def __init__(self, voice: Path = VOICE):
        from piper import PiperVoice           # imported here: tests don't need it
        if not voice.exists():
            raise FileNotFoundError(
                f"No voice at {voice}. Download it with: python -m piper.download_voices "
                f"--download-dir voices en_US-lessac-medium")
        self.voice = PiperVoice.load(str(voice))

    def speak(self, text: str, path: Path) -> Path:
        with wave.open(str(path), "wb") as w:
            self.voice.synthesize_wav(text, w)
        return path


class FakeTTS:
    """Writes a short silent WAV and remembers the text (tests)."""

    def __init__(self):
        self.spoken: list[str] = []

    def speak(self, text: str, path: Path) -> Path:
        self.spoken.append(text)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 160)
        return path


# ---------- Screen text -> something that sounds right ----------

_REPLACE = [
    (re.compile(r"\b1 h\b"), "1 hour"),                 # singular first
    (re.compile(r"(\d+) h\b"), r"\1 hours"),
    (re.compile(r"\b1 min\b"), "1 minute"),
    (re.compile(r"(\d+) min\b"), r"\1 minutes"),
    (re.compile(r"\b1x\b"), "once"),
    (re.compile(r"\b2x\b"), "twice"),
    (re.compile(r"(\d+)x\b"), r"\1 times"),
    (re.compile(r"\s*->\s*"), " to "),
    (re.compile(r"(\d)/5\b"), r"\1 out of 5"),
    (re.compile(r"\s+-\s+"), ", "),
    (re.compile(r"[*_`#>]"), ""),
    (re.compile(r"^\s*(\d+)\.\s+", re.M), r"\1: "),
]


def speakable(text: str) -> str:
    """Make the app's screen text easy to listen to (no symbols, units in words)."""
    for pattern, repl in _REPLACE:
        text = pattern.sub(repl, text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # End every line with punctuation so the voice pauses between them.
    return " ".join(ln if ln[-1] in ".?!:" else ln + "." for ln in lines)


class VoiceOut:
    """Speaks replies into the CURRENT session's folder only."""

    def __init__(self, tts: TTS, root: Path = SPEECH_DIR):
        self.tts, self.root = tts, root
        self.folder: Path | None = None
        self.count = 0

    def follow(self, session_id: str | None) -> None:
        """Call before speaking: a new (or no) session deletes the old audio."""
        wanted = self.root / session_id if session_id else None
        if self.folder is not None and self.folder != wanted:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder, self.count = None, 0
        if wanted is not None and self.folder is None:
            wanted.mkdir(parents=True, exist_ok=True)
            self.folder = wanted

    def say(self, text: str, session_id: str | None) -> Path | None:
        self.follow(session_id)
        if self.folder is None:            # nobody identified: nothing personal to say
            return None
        self.count += 1
        return self.tts.speak(speakable(text), self.folder / f"reply_{self.count:03d}.wav")

    def close(self) -> None:
        self.follow(None)
