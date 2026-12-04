"""Slash commands for the picker (`/stats`, `/settings`, `/set`, ...).

Pure logic with no Textual in it, so it can be tested directly: `run(searcher, line)` returns a Reply of
styled lines to show. The same saved settings and encrypted keys as `recall config` / `recall keys` / the web UI.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from typing import Callable

from rich.text import Text

from ..providers import resolve as R
from ..providers.catalog import all_providers
from ..search import Searcher
from ..settings import KNOWN, SettingsError

SHOWN = ["chat_provider", "chat_model", "embed_provider", "embed_model", "llm_enabled", "describe", "reasoning_effort", "llm_timeout"]
SPARK = "▁▂▃▄▅▆▇█"


@dataclass
class Reply:
    lines: list[Text] = field(default_factory=list)
    secret_for: str | None = None  # the next line typed is an API key for this provider (masked, never echoed)


@dataclass
class Command:
    name: str
    args: str  # usage hint, "" when it takes none
    summary: str
    fn: Callable[[Searcher, list[str]], Reply]


def _t(text: str = "", style: str = "") -> Text:
    return Text(text, style=style)


def _lines(*items: str | Text) -> Reply:
    return Reply([i if isinstance(i, Text) else _t(i) for i in items])


def _err(msg: str) -> Reply:
    return Reply([_t(msg, "red")])


def _changed(s: Searcher) -> None:
    s.reload()  # rebuild the provider client so the next search or explain uses the new settings


# ---- stats ----------------------------------------------------------------------------------------
def cmd_stats(s: Searcher, args: list[str]) -> Reply:
    st = s.stats()
    out = [_t(f"{st['total_runs']:,} runs · {st['unique_commands']:,} unique · {st['failures']:,} failed", "bold")]
    pend = []
    if st["pending_descriptions"]:
        pend.append(f"{st['pending_descriptions']} awaiting description")
    if st["pending_embeddings"]:
        pend.append(f"{st['pending_embeddings']} awaiting embedding")
    out.append(_t("  " + (" · ".join(pend) if pend else "everything is described and embedded"), "dim"))
    daily = st["daily"][-14:]
    if daily:
        top = max(d["runs"] for d in daily) or 1
        spark = "".join(SPARK[min(len(SPARK) - 1, round(d["runs"] / top * (len(SPARK) - 1)))] for d in daily)
        out += [_t(), _t(f"last {len(daily)} active days  {spark}  (peak {top}/day)")]
    for title, rows, key in (("top programs", st["top_programs"][:6], "name"), ("top repos", st["top_repos"][:5], "name"), ("most failing", st["top_failing"][:4], "cmd")):
        if rows:
            out += [_t(), _t(title, "bold")]
            out += [_t(f"  {r['count']:>5}  {r[key] if len(r[key]) <= 80 else r[key][:77] + '…'}") for r in rows]
    return Reply(out)


# ---- settings -------------------------------------------------------------------------------------
def cmd_settings(s: Searcher, args: list[str]) -> Reply:
    out = []
    for key in SHOWN:
        v = R.setting(s.cfg, s.settings, key)
        out.append(_t(f"{key:<17} {v.value or '(auto)':<34} ", "") + _t(v.source, "dim"))
    for key, value in sorted(s.settings.all().items()):
        if key.startswith("provider."):
            out.append(_t(f"{key:<17} {value:<34} ") + _t("settings", "dim"))
    out += [_t(), _t("change with /set <key> <value>; /unset <key> goes back to the default", "dim")]
    return Reply(out)


def cmd_set(s: Searcher, args: list[str]) -> Reply:
    if len(args) < 2:
        keys = ", ".join(sorted(KNOWN)) + ", provider.<id>.base_url"
        return _lines("usage: /set <key> <value>", _t(f"keys: {keys}", "dim"), _t("example: /set chat_provider anthropic", "dim"))
    key, value = args[0], " ".join(args[1:])
    try:
        s.settings.set(key, value)
    except SettingsError as e:
        return _err(str(e))
    _changed(s)
    out = [_t(f"{key} = {value}", "green")]
    if key in s.cfg.env_overrides:
        out.append(_t("saved, but an environment variable for this setting overrides it", "yellow"))
    return Reply(out)


def cmd_unset(s: Searcher, args: list[str]) -> Reply:
    if len(args) != 1:
        return _err("usage: /unset <key>")
    try:
        s.settings.set(args[0], None)
    except SettingsError as e:
        return _err(str(e))
    _changed(s)
    return _lines(_t(f"{args[0]} unset", "green"))


def cmd_providers(s: Searcher, args: list[str]) -> Reply:
    chat, emb = R.chat_provider(s.cfg, s.settings).value, R.embed_provider(s.cfg, s.settings).value
    out = [_t(f"{'provider':<12} {'chat':<7} {'embed':<7} key", "bold")]
    for p in all_providers():
        key = R.api_key(s.cfg, p.id, s.settings)
        state = "not needed" if not p.needs_key else (f"set ({key.source})" if key.value else "missing")
        mark = lambda on, active: ("active" if active else "yes") if on else "-"  # noqa: E731
        line = _t(f"{p.id:<12} {mark(p.chat, p.id == chat):<7} {mark(p.embeddings, p.id == emb):<7} {state}")
        if p.id in (chat, emb):
            line.stylize("green")
        elif state == "missing":
            line.stylize("dim")
        out.append(line)
    out += [_t(), _t("pick with /set chat_provider <id> and /set embed_provider <id>; add a key with /key <id>", "dim")]
    return Reply(out)


# ---- API keys -------------------------------------------------------------------------------------
def cmd_key(s: Searcher, args: list[str]) -> Reply:
    if not args:
        out = [_t(f"{'provider':<12} key", "bold")]
        for p in all_providers():
            if not p.needs_key:
                continue
            hint = s.settings.hint(p.id)
            key = R.api_key(s.cfg, p.id, s.settings)
            state = f"saved ({hint})" if hint else (f"set ({key.source})" if key.value else "missing")
            out.append(_t(f"{p.id:<12} {state}", "" if key.value else "dim"))
        out += [_t(), _t("/key <provider> asks for a key (masked); /key rm <provider> deletes the saved one", "dim")]
        return Reply(out)
    if args[0] in ("rm", "remove", "delete"):
        if len(args) != 2:
            return _err("usage: /key rm <provider>")
        done = s.settings.delete_secret(args[1])
        _changed(s)
        return _lines(_t("removed", "green") if done else _t(f"no saved key for {args[1]}", "yellow"))
    provider = args[0]
    try:
        info = next(p for p in all_providers() if p.id == provider)
    except StopIteration:
        return _err(f"unknown provider {provider!r}; /providers lists them")
    if not info.needs_key:
        return _lines(f"{info.label} doesn't need an API key")
    return Reply([_t(f"paste the {info.label} API key and press Enter (Esc cancels)", "yellow")], secret_for=provider)


def save_key(s: Searcher, provider: str, key: str) -> Reply:
    try:
        s.settings.set_secret(provider, key)
    except SettingsError as e:
        return _err(str(e))
    _changed(s)
    return Reply([_t(f"saved (encrypted) key for {provider}", "green")])


# ---- registry -------------------------------------------------------------------------------------
def cmd_help(s: Searcher, args: list[str]) -> Reply:
    out = [_t("commands (type / to list them, Tab to complete)", "bold")]
    out += [_t(f"  {('/' + c.name + ' ' + c.args).strip():<26} {c.summary}") for c in COMMANDS]
    return Reply(out)


def cmd_quit(s: Searcher, args: list[str]) -> Reply:
    raise SystemExit  # the app catches this and exits


COMMANDS: list[Command] = [
    Command("stats", "", "history summary: counts, activity, top programs and repos", cmd_stats),
    Command("settings", "", "show providers, models and where each value comes from", cmd_settings),
    Command("set", "<key> <value>", "save a setting, e.g. /set chat_provider ollama", cmd_set),
    Command("unset", "<key>", "remove a saved setting (back to the default)", cmd_unset),
    Command("providers", "", "list chat/embedding providers and which have keys", cmd_providers),
    Command("key", "[provider]", "list API keys, or save one (masked input); `rm <provider>` deletes", cmd_key),
    Command("help", "", "list these commands", cmd_help),
    Command("quit", "", "close the picker", cmd_quit),
]
BY_NAME = {c.name: c for c in COMMANDS}


def matching(prefix: str) -> list[Command]:
    """Commands whose name starts with what's typed after the slash (the first word only)."""
    word = prefix.lstrip("/").split(" ", 1)[0].lower()
    return [c for c in COMMANDS if c.name.startswith(word)]


def run(s: Searcher, line: str) -> Reply:
    try:
        parts = shlex.split(line.strip().lstrip("/"))
    except ValueError as e:
        return _err(f"can't read that: {e}")
    if not parts:
        return cmd_help(s, [])
    cmd = BY_NAME.get(parts[0].lower())
    if cmd is None:
        close = [c.name for c in matching(parts[0])]
        return _err(f"unknown command /{parts[0]}" + (f" — did you mean /{close[0]}?" if close else "; /help lists them"))
    return cmd.fn(s, parts[1:])
