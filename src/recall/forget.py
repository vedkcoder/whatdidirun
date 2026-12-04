"""Delete recorded history: runs from SQLite, then orphaned texts from FTS and the vector index.

A selection is a set of filters that are ANDed together. Deleting runs may leave a unique command
text with no runs; those texts (and their vectors) are removed too. An empty selection never
matches anything unless `everything` is set, so a bug upstream can't wipe the database.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime

from .config import Config


@dataclass
class Selector:
    text_ids: list[int] | None = None  # every run of these unique commands
    repo: str | None = None
    since: float | None = None
    until: float | None = None
    match: str | None = None  # case-insensitive substring of the stored (redacted) command
    everything: bool = False

    def is_empty(self) -> bool:
        return not (self.everything or self.text_ids is not None or self.repo or self.since is not None or self.until is not None or self.match)

    def bulk(self) -> bool:
        return self.text_ids is None or len(self.text_ids) > 1


@dataclass
class Outcome:
    runs: int = 0
    commands: int = 0  # unique commands left with no runs, which were removed
    samples: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"runs": self.runs, "commands": self.commands, "samples": self.samples}


def _where(sel: Selector) -> tuple[str, list]:
    if sel.is_empty():
        raise ValueError("refusing to delete without a selection")
    clauses, args = [], []
    if sel.text_ids is not None:
        clauses.append("text_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps([int(i) for i in sel.text_ids]))
    if sel.repo:
        clauses.append("git_repo = ?")
        args.append(sel.repo)
    if sel.since is not None:
        clauses.append("ts >= ?")
        args.append(sel.since)
    if sel.until is not None:
        clauses.append("ts < ?")
        args.append(sel.until)
    if sel.match:
        clauses.append("instr(lower(cmd), lower(?)) > 0")
        args.append(sel.match)
    return (" AND ".join(clauses) or "1=1"), args


def preview(conn: sqlite3.Connection, sel: Selector, samples: int = 5) -> Outcome:
    """What `delete` would remove, without removing it."""
    where, args = _where(sel)
    runs = conn.execute(f"SELECT count(*) FROM commands WHERE {where}", args).fetchone()[0]
    # A unique command disappears only if every one of its runs is selected.
    gone = conn.execute(
        f"SELECT count(*) FROM (SELECT text_id FROM commands GROUP BY text_id "
        f"HAVING sum(CASE WHEN {where} THEN 0 ELSE 1 END) = 0)",
        args,
    ).fetchone()[0]
    rows = conn.execute(f"SELECT cmd FROM commands WHERE {where} GROUP BY text_id ORDER BY max(ts) DESC LIMIT ?", [*args, samples])
    return Outcome(runs=runs, commands=gone, samples=[r[0] for r in rows])


def delete(conn: sqlite3.Connection, cfg: Config, sel: Selector) -> Outcome:
    out = preview(conn, sel, samples=0)
    where, args = _where(sel)
    touched = [r[0] for r in conn.execute(f"SELECT DISTINCT text_id FROM commands WHERE {where}", args)]
    with conn:
        conn.execute(f"DELETE FROM commands WHERE {where}", args)
        orphans = [
            r[0]
            for r in conn.execute(
                "SELECT text_id FROM cmd_texts WHERE text_id IN (SELECT value FROM json_each(?)) "
                "AND NOT EXISTS (SELECT 1 FROM commands c WHERE c.text_id = cmd_texts.text_id)",
                (json.dumps(touched),),
            )
        ]
        conn.execute("DELETE FROM cmd_texts WHERE text_id IN (SELECT value FROM json_each(?))", (json.dumps(orphans),))
    out.commands = len(orphans)
    delete_vectors(cfg, orphans)
    if sel.everything:
        # Commands recorded but not yet ingested live in the spool.
        try:
            cfg.spool_path.write_text("", encoding="utf-8")
        except OSError:
            pass
    if out.runs and sel.bulk():
        # Rewrite the file so deleted text (possibly with a secret the redactor missed) isn't left in free pages.
        try:
            conn.execute("INSERT INTO cmd_fts(cmd_fts) VALUES ('optimize')")
            conn.commit()
            conn.execute("VACUUM")
        except sqlite3.Error:
            pass
    return out


def delete_vectors(cfg: Config, text_ids: list[int]) -> None:
    """Remove vectors from every embedding-model collection (best effort: SQLite is the source of truth)."""
    if not text_ids or not cfg.chroma_path.exists():
        return
    try:
        from .vectors import _client

        client = _client(str(cfg.chroma_path))
        ids = [str(i) for i in text_ids]
        for item in client.list_collections():
            name = getattr(item, "name", item)  # older chromadb returns objects, newer returns names
            if str(name).startswith("cmds-"):
                col = client.get_collection(name)
                for i in range(0, len(ids), 500):
                    col.delete(ids=ids[i : i + 500])
    except Exception:  # noqa: BLE001 - a stale vector is harmless: search drops ids with no matching text
        pass


_REL = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhdw])$", re.I)
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


def parse_when(text: str, now: float | None = None) -> float:
    """'30m', '2h', '7d', '1w' (that long ago), or a date/time such as 2026-03-01 or '2026-03-01 14:30'."""
    text = text.strip()
    now = time.time() if now is None else now
    if m := _REL.match(text):
        return now - float(m.group(1)) * _UNITS[m.group(2).lower()]
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    raise ValueError(f"can't read {text!r} as a time; use e.g. 2h, 7d, 2w or 2026-03-01")
