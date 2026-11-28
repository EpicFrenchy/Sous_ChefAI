"""End-to-end: both recipes run to completion in the terminal console, and the log replays."""

import asyncio
import io
from pathlib import Path

import pytest

from app.console.__main__ import main, run_console
from app.recipes.loader import find_recipe, load_recipe
from app.storage.replay import replay
from app.storage.session_log import parse_log

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = {
    "pancakes": ROOT / "data/console/pancakes.txt",
    "chocolate_chip_cookies": ROOT / "data/console/cookies.txt",
}


@pytest.mark.parametrize("recipe", sorted(SCRIPTS))
def test_console_runs_recipe_to_completion_and_log_replays(recipe: str) -> None:
    out, log = io.StringIO(), io.StringIO()
    lines = SCRIPTS[recipe].read_text().splitlines()
    con = asyncio.run(run_console(load_recipe(find_recipe(recipe)), lines, out=out, log=log))
    text = out.getvalue()
    assert con.ended, text
    assert "session ended (completed)" in text
    assert "🔊 safety" in text
    res = replay(parse_log(log.getvalue()))
    assert res.identical, res.divergence.describe() if res.divergence else ""


def test_console_commands(tmp_path: Path) -> None:
    script = tmp_path / "s.txt"
    script.write_text(
        "\n".join(
            [
                ":help",
                ":status",
                ":fill",  # nothing tracking yet
                ":show 2",  # wrong container (sugar)
                ":show nonexistent",
                ":show flour",
                ":pour 100",
                ":lift",
                ":replace",
                ":bump 20",
                ":spike",
                ":disconnect 2",
                "done",
                ":bogus",
                ":pour notanumber",
                ":quit",
                "never reached",
            ]
        )
    )
    log = tmp_path / "log.jsonl"
    rc = main(["--recipe", "test_mini", "--script", str(script), "--log", str(log)])
    assert rc == 1  # quit before the recipe finished
    assert replay(parse_log(log.read_text())).identical


def test_console_interactive_reader() -> None:
    feed = iter(["repeat", ":quit"])
    out = io.StringIO()
    con = asyncio.run(
        run_console(
            load_recipe(find_recipe("test_mini")), None, out=out, read_line=lambda: next(feed)
        )
    )
    assert out.getvalue().count("First, the all-purpose flour") == 2
    assert not con.ended


@pytest.mark.models
def test_console_voice_only_pancakes() -> None:
    """Voice-only console: 'say:' lines go through TTS -> VAD -> Whisper -> intent."""
    from app.voice.models import have_piper, have_whisper

    if not (have_whisper() and have_piper("en_US-ryan-medium")):
        pytest.skip("run `make models`")
    out = io.StringIO()
    lines = (ROOT / "data/console/pancakes_voice.txt").read_text().splitlines()
    con = asyncio.run(run_console(load_recipe(find_recipe("pancakes")), lines, out=out, audio=True))
    text = out.getvalue()
    assert con.ended, text
    # Whisper's punctuation varies ("left?" / "left," / "left."): check the words and the answer.
    assert "🎙 heard: 'How much time is left" in text
    assert "seconds left" in text or "minutes left" in text or "minute left" in text
