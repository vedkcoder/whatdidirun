"""Slash commands in the picker: the pure command logic, then the Textual app driving it."""

import asyncio
import time

import pytest

from recall.db import insert_run
from recall.search import Searcher
from recall.settings import store_for
from recall.tui import commands as C

SECRET = "sk-test-VERY-SECRET-abcd1234"


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    for v in ["RECALL_SECRET_KEY", "RECALL_CHAT_PROVIDER", "RECALL_EMBED_PROVIDER", "RECALL_CHAT_MODEL", "OPENAI_API_KEY",
              "ANTHROPIC_API_KEY", "GROQ_API_KEY"]:
        monkeypatch.delenv(v, raising=False)


@pytest.fixture
def searcher(cfg, conn):
    now = time.time()
    for cmd, ago in [("ls -la", 100), ("ls -la", 50), ("docker build .", 30)]:
        insert_run(conn, {"cmd": cmd, "ts": now - ago, "exit_code": 1 if "docker" in cmd else 0, "cwd": "/x"})
    conn.commit()
    return Searcher(cfg, conn)


def text(reply) -> str:
    return "\n".join(l.plain for l in reply.lines)


def test_stats(searcher):
    out = text(C.run(searcher, "/stats"))
    assert "3 runs" in out and "2 unique" in out and "1 failed" in out
    assert "ls" in out and "docker" in out


def test_settings_set_unset(searcher):
    assert "chat_provider" in text(C.run(searcher, "/settings"))
    assert "chat_provider = ollama" in text(C.run(searcher, "/set chat_provider ollama"))
    assert store_for(searcher.cfg).get("chat_provider") == "ollama"
    assert "ollama" in text(C.run(searcher, "/settings"))
    C.run(searcher, "/unset chat_provider")
    assert store_for(searcher.cfg).get("chat_provider") in (None, "")


def test_set_errors(searcher):
    assert "unknown setting" in text(C.run(searcher, "/set nonsense 1"))
    assert "usage" in text(C.run(searcher, "/set chat_provider"))
    assert "doesn't offer chat" in text(C.run(searcher, "/set chat_provider nosuch")) or "unknown" in text(C.run(searcher, "/set chat_provider nosuch")).lower()


def test_set_warns_when_env_overrides(searcher, monkeypatch):
    searcher.cfg.env_overrides = {*searcher.cfg.env_overrides, "chat_model"}
    assert "overrides" in text(C.run(searcher, "/set chat_model foo"))


def test_unknown_and_help(searcher):
    assert "did you mean /stats" in text(C.run(searcher, "/stat"))
    assert "unknown command" in text(C.run(searcher, "/zzz"))
    assert "/settings" in text(C.run(searcher, "/help"))
    assert [c.name for c in C.matching("/se")] == ["settings", "set"]


def test_keys_never_echo_the_secret(searcher):
    r = C.run(searcher, "/key openai")
    assert r.secret_for == "openai"
    assert SECRET not in text(C.save_key(searcher, "openai", SECRET))
    listing = text(C.run(searcher, "/key"))
    assert "saved" in listing and SECRET not in listing
    assert searcher.settings.secret("openai") == SECRET
    assert "removed" in text(C.run(searcher, "/key rm openai"))
    assert searcher.settings.secret("openai") is None
    assert "doesn't need" in text(C.run(searcher, "/key lmstudio"))
    assert "unknown provider" in text(C.run(searcher, "/key nosuch"))


# ---- the app --------------------------------------------------------------------------------------

def drive(cfg, conn, fake_lm, script):
    from recall.tui.app import RecallApp

    async def go():
        app = RecallApp(cfg, conn, "")
        async with app.run_test() as pilot:
            await pilot.pause(0.5)
            await script(app, pilot)

    asyncio.run(go())


def shown(app) -> str:
    return app.last_output


def test_app_runs_stats_and_returns_to_search(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/stats")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.query_one("#outbox").has_class("show")
        assert "3 runs" in shown(app)
        await pilot.press("escape")  # clears the command, does not close the picker
        await pilot.pause(0.6)
        assert app.is_running and not app.query_one("#outbox").has_class("show")
        assert app.results  # normal search is back

    drive(cfg, conn, fake_lm, script)


def test_app_partial_name_runs_highlighted(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/sett")
        await pilot.press("enter")  # `settings` takes no arguments, so it runs
        await pilot.pause(0.2)
        assert "chat_provider" in shown(app)
        await pilot.press("ctrl+u", *"/se", "tab")
        await pilot.pause(0.1)
        assert app.query_one("Input").value == "/settings"

    drive(cfg, conn, fake_lm, script)


def test_app_set_from_the_picker(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/set chat_provider ollama")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert store_for(cfg).get("chat_provider") == "ollama"
        assert "chat_provider = ollama" in shown(app)

    drive(cfg, conn, fake_lm, script)


def test_app_key_entry_is_masked_and_not_searched(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/key openai")
        await pilot.press("enter")
        await pilot.pause(0.2)
        inp = app.query_one("Input")
        assert inp.password is True
        await pilot.press(*SECRET)
        await pilot.pause(0.2)
        assert SECRET not in shown(app)
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert inp.password is False and inp.value == ""
        assert store_for(cfg).secret("openai") == SECRET
        assert SECRET not in shown(app) and "saved" in shown(app)

    drive(cfg, conn, fake_lm, script)


def test_app_key_entry_can_be_cancelled(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/key openai", "enter")
        await pilot.pause(0.2)
        await pilot.press(*"sk-abc", "escape")
        await pilot.pause(0.2)
        assert store_for(cfg).secret("openai") is None
        assert app.is_running and app.query_one("Input").password is False

    drive(cfg, conn, fake_lm, script)


def test_app_quit_command(searcher, cfg, conn, fake_lm):
    async def script(app, pilot):
        await pilot.press(*"/quit", "enter")
        await pilot.pause(0.2)
        assert not app.is_running

    drive(cfg, conn, fake_lm, script)
