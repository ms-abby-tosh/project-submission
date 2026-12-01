"""Milestone 3: text-to-speech (offline), tested with FakeTTS (no voice model)."""

import wave

import pytest

from app.tts import FakeTTS, VoiceOut, speakable


@pytest.mark.parametrize("screen, spoken", [
    ("Update CV (1 h) - from today", "Update CV (1 hour), from today."),
    ("Write cover letter (1 h 15 min, your usual)", "Write cover letter (1 hour 15 minutes, your usual)."),
    ("Call recruiter (30 min) -> Friday", "Call recruiter (30 minutes) to Friday."),
    ("moved 1x", "moved once."),
    ("moved 2x", "moved twice."),
    ("moved 3x", "moved 3 times."),
    ("Today was rated 2/5", "Today was rated 2 out of 5."),
    ("  1. Morning run (30 min)\n  2. Stretching (1 min)", "1: Morning run (30 minutes). 2: Stretching (1 minute)."),
    ("**Done** `x`", "Done x."),
])
def test_screen_text_is_made_easy_to_listen_to(screen, spoken):
    assert speakable(screen) == spoken


def test_each_reply_becomes_a_wav_in_the_sessions_folder(tmp_path):
    tts = FakeTTS()
    v = VoiceOut(tts, tmp_path)
    p1 = v.say("Hi Sarah! Say 'briefing'.", "s1")
    p2 = v.say("You have 2 tasks (45 min).", "s1")
    assert p1.parent == p2.parent == tmp_path / "s1"
    assert [p1.name, p2.name] == ["reply_001.wav", "reply_002.wav"]
    with wave.open(str(p2)) as w:
        assert w.getnframes() > 0
    assert tts.spoken[1] == "You have 2 tasks (45 minutes)."


@pytest.mark.isolation
def test_switching_user_deletes_the_previous_persons_audio(tmp_path):
    v = VoiceOut(FakeTTS(), tmp_path)
    sarah = v.say("Sarah's tasks: Write cover letter.", "sarah-session")
    v.say("Hi Alex!", "alex-session")
    assert not sarah.exists() and not (tmp_path / "sarah-session").exists()
    assert (tmp_path / "alex-session" / "reply_001.wav").exists()


@pytest.mark.isolation
def test_bye_and_quit_delete_the_audio(tmp_path):
    v = VoiceOut(FakeTTS(), tmp_path)
    v.say("Your plan for tomorrow.", "s1")
    assert v.say("Bye! Session ended.", None) is None        # session gone: nothing kept
    assert not (tmp_path / "s1").exists()
    v.say("Hi again.", "s2")
    v.close()
    assert list(tmp_path.iterdir()) == []


def test_nothing_is_spoken_before_anyone_is_identified(tmp_path):
    tts = FakeTTS()
    assert VoiceOut(tts, tmp_path).say("Who am I talking to?", None) is None
    assert tts.spoken == []
