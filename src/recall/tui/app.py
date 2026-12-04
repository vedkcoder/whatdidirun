"""Textual picker: type a description, pick a command, it lands on your prompt."""

from __future__ import annotations

import sqlite3

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from ..config import Config
from ..fmt import ago, short_path
from ..search import Result, Searcher
from . import commands as cmds


class RecallApp(App[str]):
    CSS = """
    Screen { background: $surface; }
    #query { border: tall $accent; margin: 0 1; }
    #status { color: $text-muted; padding: 0 2; height: 1; }
    #results { margin: 0 1; border: none; height: 1fr; }
    #outbox { display: none; margin: 0 1; height: 1fr; }
    #outbox.show { display: block; }
    #output { padding: 0 1; }
    #explain { display: none; margin: 0 1; padding: 0 1; border: round $secondary; height: auto; max-height: 12; }
    #explain.show { display: block; }
    """
    BINDINGS = [
        Binding("escape", "quit_empty", "Cancel", priority=True),
        Binding("tab", "complete", "Complete /command", show=False, priority=True),
        Binding("enter", "choose", "Use command", priority=True),
        Binding("down", "move(1)", "Down", show=False, priority=True),
        Binding("up", "move(-1)", "Up", show=False, priority=True),
        Binding("ctrl+s", "toggle_smart", "Smart (LLM)", priority=True),
        Binding("ctrl+t", "explain", "Explain", priority=True),  # ctrl+e is end-of-line in Input
        Binding("ctrl+d", "delete", "Delete (press twice)", priority=True),
    ]

    def __init__(self, cfg: Config, conn: sqlite3.Connection, query: str = ""):
        super().__init__()
        self.searcher = Searcher(cfg, conn)
        self.initial = query
        self.smart = False
        self.results: list[Result] = []
        self._refreshed = False
        self._pending_delete: int | None = None  # text_id armed by the first Ctrl-D
        self._restore: int | None = None  # keep the cursor's place after a delete
        self._secret_for: str | None = None  # provider whose API key the next typed line is (masked entry)
        self._skip_changed = 0  # programmatic edits of the input that must not trigger a search
        self._suggest: list[cmds.Command] = []
        self.last_output = ""

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Input(value=self.initial, placeholder="Describe the command… e.g. 'resize images failed last week'", id="query")
            yield Static("", id="status")
            yield OptionList(id="results")
            with VerticalScroll(id="outbox"):
                yield Static("", id="output")
            yield Static("", id="explain")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self.run_search(self.initial)
        self._warm()

    @work(thread=True, group="warm")
    def _warm(self) -> None:
        self.searcher.warm()
        # Re-run the current query now that semantic search is available.
        self.call_from_thread(lambda: self.run_search(self.query_one(Input).value, debounce=False))

    @on(Input.Changed)
    def _changed(self, event: Input.Changed) -> None:
        if self._skip_changed:
            self._skip_changed -= 1
            return
        if self._secret_for:
            return  # a typed API key: never searched, never shown
        if event.value.startswith("/"):
            self._show_suggestions(event.value)
            return
        self._hide_output()
        self.run_search(event.value)

    # ---- slash commands ----------------------------------------------------------------------
    def _in_command_mode(self) -> bool:
        return self._secret_for is not None or self.query_one(Input).value.startswith("/")

    def _set_input(self, value: str) -> None:
        inp = self.query_one(Input)
        if inp.value != value:
            self._skip_changed += 1
            inp.value = value
        inp.cursor_position = len(value)

    def _hide_output(self) -> None:
        self.query_one("#outbox").remove_class("show")
        self.query_one(OptionList).display = True

    def _show_output(self, reply: cmds.Reply) -> None:
        from rich.console import Group

        self.last_output = "\n".join(line.plain for line in reply.lines)  # plain copy, for tests
        self.query_one("#output", Static).update(Group(*reply.lines))
        self.query_one("#outbox").add_class("show")
        self.query_one(OptionList).display = False
        self.query_one("#explain").remove_class("show")

    def _show_suggestions(self, value: str) -> None:
        self._hide_output()
        self.results = []
        self._suggest = cmds.matching(value)
        ol = self.query_one(OptionList)
        ol.clear_options()
        for c in self._suggest:
            t = Text()
            t.append(f"/{c.name}", style="bold")
            t.append(f" {c.args}", style="cyan")
            t.append(f"   {c.summary}", style="dim")
            ol.add_option(Option(t))
        if self._suggest:
            ol.highlighted = 0
        self.query_one("#status", Static).update(
            "commands · Enter runs · Tab completes · Esc clears" if self._suggest else "no such command; /help lists them"
        )

    def _run_command(self, value: str) -> None:
        word = value.lstrip("/").split(" ", 1)[0].lower()
        if word not in cmds.BY_NAME and self._suggest:
            # A partial name: take the highlighted suggestion. Commands that need arguments wait for them.
            idx = self.query_one(OptionList).highlighted or 0
            c = self._suggest[min(idx, len(self._suggest) - 1)]
            if c.args:
                self._set_input(f"/{c.name} ")
                self._show_suggestions(f"/{c.name} ")
                return
            value = f"/{c.name}"
        try:
            reply = cmds.run(self.searcher, value)
        except SystemExit:
            self.exit(None)
            return
        except Exception as e:  # noqa: BLE001 - a bad command must not close the picker
            reply = cmds.Reply([Text(f"{type(e).__name__}: {e}", style="red")])
        if reply.secret_for:
            inp = self.query_one(Input)
            self._secret_for = reply.secret_for
            self._set_input("")
            inp.password = True
            inp.placeholder = f"{reply.secret_for} API key (hidden)"
        self.query_one("#status", Static).update("command output · type to search again · Esc clears")
        self._show_output(reply)

    def _finish_secret(self, save: bool) -> None:
        inp = self.query_one(Input)
        provider, key = self._secret_for, inp.value
        self._secret_for = None
        inp.password = False
        inp.placeholder = "Describe the command… e.g. 'resize images failed last week'"
        self._set_input("")
        reply = cmds.save_key(self.searcher, provider, key) if save and key else cmds.Reply([Text("cancelled", style="dim")])
        self.query_one("#status", Static).update("command output · type to search again · Esc clears")
        self._show_output(reply)

    def action_complete(self) -> None:
        if self.query_one(Input).value.startswith("/") and self._suggest and not self._secret_for:
            idx = self.query_one(OptionList).highlighted or 0
            c = self._suggest[min(idx, len(self._suggest) - 1)]
            self._set_input(f"/{c.name} " if c.args else f"/{c.name}")
            self._show_suggestions(self.query_one(Input).value)

    @work(exclusive=True, thread=True)
    def run_search(self, q: str, debounce: bool = True) -> None:
        import time

        if debounce:
            time.sleep(0.2)  # exclusive worker: a newer keystroke cancels this one
        if self._workers_cancelled():
            return
        # Pull new commands from the spool once the vector index is up (so they get embedded too).
        refresh = not self._refreshed and self.searcher.vectors_ready
        self._refreshed = self._refreshed or refresh
        resp = self.searcher.search(q, limit=40, smart=self.smart and bool(q.strip()), refresh=refresh, wait_vectors=False)
        self.call_from_thread(self._show, resp)

    def _workers_cancelled(self) -> bool:
        from textual.worker import get_current_worker

        return get_current_worker().is_cancelled

    def _show(self, resp) -> None:
        if self._in_command_mode():
            return  # a slow search finished after the user switched to a /command
        self._pending_delete = None
        self.results = resp.results
        ol = self.query_one(OptionList)
        ol.clear_options()
        for r in resp.results:
            t = Text()
            t.append("✗ " if r.last_exit not in (0, None) else "  ", style="red")
            t.append(r.cmd.replace("\n", " ⏎ "), style="bold")
            meta = " · ".join(x for x in [ago(r.last_ts), short_path(r.last_cwd) or (r.git_repo or ""), f"{r.runs}×" if r.runs > 1 else ""] if x)
            t.append(f"   {meta}", style="dim")
            ol.add_option(Option(t))
        if resp.results:
            ol.highlighted = 0 if self._restore is None else min(self._restore, len(resp.results) - 1)
        self._restore = None
        bits = [resp.mode + (" + llm" if self.smart else "") + ("" if self.searcher.vectors_ready else " (loading semantic index…)")]
        if resp.notes:
            bits.append("filters: " + ", ".join(resp.notes))
        bits += resp.warnings[:1]
        self.query_one("#status", Static).update(f"{len(resp.results)} results · " + " · ".join(bits))
        self.query_one("#explain").remove_class("show")

    def _current(self) -> Result | None:
        idx = self.query_one(OptionList).highlighted
        return self.results[idx] if idx is not None and idx < len(self.results) else None

    def action_move(self, delta: int) -> None:
        self._pending_delete = None
        ol = self.query_one(OptionList)
        if ol.option_count:
            ol.highlighted = max(0, min(ol.option_count - 1, (ol.highlighted or 0) + delta))

    def action_choose(self) -> None:
        if self._secret_for:
            self._finish_secret(save=True)
            return
        value = self.query_one(Input).value
        if value.startswith("/"):
            self._run_command(value)
            return
        r = self._current()
        self.exit(r.cmd if r else None)

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        if self._in_command_mode():
            return
        self.exit(self.results[event.option_index].cmd)

    def action_quit_empty(self) -> None:
        if self._secret_for:
            self._finish_secret(save=False)
        elif self._in_command_mode() or self.query_one("#outbox").has_class("show"):
            self._set_input("")  # leave command mode instead of closing the picker
            self._hide_output()
            self.run_search("", debounce=False)
        else:
            self.exit(None)

    def action_delete(self) -> None:
        r = None if self._in_command_mode() else self._current()
        if r is None:
            return
        if self._pending_delete != r.text_id:
            self._pending_delete = r.text_id
            runs = f"{r.runs} runs" if r.runs > 1 else "1 run"
            self.notify(f"Ctrl-D again to delete this command and its {runs}. Moving or typing cancels.", severity="warning", timeout=4)
            return
        self._pending_delete = None
        from ..forget import Selector, delete

        delete(self.searcher.conn, self.searcher.cfg, Selector(text_ids=[r.text_id]))
        self.notify("Deleted")
        self._restore = self.query_one(OptionList).highlighted
        self.run_search(self.query_one(Input).value, debounce=False)

    def action_toggle_smart(self) -> None:
        self.smart = not self.smart
        self.notify(f"Smart mode {'on' if self.smart else 'off'}")
        self.run_search(self.query_one(Input).value)

    def action_explain(self) -> None:
        if r := self._current():
            box = self.query_one("#explain", Static)
            box.update("Explaining…")
            box.add_class("show")
            self._explain(r.cmd)

    @work(thread=True)
    def _explain(self, cmd: str) -> None:
        from ..llm import LLMError

        try:
            text = self.searcher.explain(cmd)
        except LLMError as e:
            text = str(e)
        self.call_from_thread(self.query_one("#explain", Static).update, text)


def run(cfg: Config, conn: sqlite3.Connection, query: str = "") -> str | None:
    return RecallApp(cfg, conn, query).run()
