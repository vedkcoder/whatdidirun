import time

import pytest

from recall import forget as F
from recall.db import insert_run

NOW = time.time()


def add(conn, cmd, ago=0, repo=None):
    insert_run(conn, {"cmd": cmd, "ts": NOW - ago, "exit_code": 0, "git_repo": repo, "cwd": "/x"})


@pytest.fixture
def filled(conn):
    add(conn, "ls -la", ago=7200)
    add(conn, "ls -la", ago=10)
    add(conn, "docker build .", ago=60, repo="api")
    add(conn, "mysql -p hunter2", ago=30)
    conn.commit()
    return conn


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_empty_selection_refused(filled, cfg):
    with pytest.raises(ValueError):
        F.delete(filled, cfg, F.Selector())
    assert count(filled, "commands") == 4


def test_match_removes_text_and_fts(filled, cfg):
    out = F.delete(filled, cfg, F.Selector(match="MYSQL"))
    assert (out.runs, out.commands) == (1, 1)
    assert count(filled, "cmd_texts") == 2
    assert filled.execute("SELECT count(*) FROM cmd_fts WHERE cmd_fts MATCH 'mysql'").fetchone()[0] == 0


def test_time_range_keeps_text_with_remaining_runs(filled, cfg):
    sel = F.Selector(until=NOW - 3600)  # only the old `ls -la` run
    p = F.preview(filled, sel)
    assert (p.runs, p.commands) == (1, 0)
    out = F.delete(filled, cfg, sel)
    assert (out.runs, out.commands) == (1, 0)
    assert filled.execute("SELECT count(*) FROM commands WHERE cmd = 'ls -la'").fetchone()[0] == 1
    assert count(filled, "cmd_texts") == 3


def test_filters_combine(filled, cfg):
    assert F.preview(filled, F.Selector(repo="api", match="ls")).runs == 0
    assert F.preview(filled, F.Selector(repo="api")).runs == 1


def test_text_ids_and_everything(filled, cfg):
    tid = filled.execute("SELECT text_id FROM cmd_texts WHERE cmd = 'ls -la'").fetchone()[0]
    assert F.delete(filled, cfg, F.Selector(text_ids=[tid])).runs == 2
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.spool_path.write_text('{"cmd": "pending"}\n')
    F.delete(filled, cfg, F.Selector(everything=True))
    assert count(filled, "commands") == 0 and count(filled, "cmd_texts") == 0
    assert cfg.spool_path.read_text() == ""


def test_vectors_removed(filled, cfg):
    from recall.vectors import _client

    tid = filled.execute("SELECT text_id FROM cmd_texts WHERE cmd LIKE 'mysql%'").fetchone()[0]
    col = _client(str(cfg.chroma_path)).get_or_create_collection("cmds-test", embedding_function=None)
    col.upsert(ids=[str(tid), "999"], embeddings=[[1.0, 0.0], [0.0, 1.0]])
    F.delete(filled, cfg, F.Selector(match="mysql"))
    assert col.get(ids=[str(tid), "999"])["ids"] == ["999"]


def test_parse_when():
    assert F.parse_when("2h", now=1000 + 7200) == 1000
    assert F.parse_when("1w", now=7 * 86400) == 0
    assert F.parse_when("2026-03-01") > 0
    with pytest.raises(ValueError):
        F.parse_when("yesterday-ish")


def test_api_guard_and_delete(filled, cfg):
    from fastapi.testclient import TestClient

    from recall.web.api import create_app

    c = TestClient(create_app(cfg, background_indexer=False), base_url="http://127.0.0.1:8765")
    h = {"X-Recall-Request": "1"}
    assert c.post("/api/history/delete", json={"match": "ls"}).status_code == 403  # no CSRF header
    assert c.post("/api/history/delete", json={}, headers=h).status_code == 400  # nothing chosen
    assert c.post("/api/history/preview", json={"match": "ls"}, headers=h).json()["runs"] == 2
    assert c.post("/api/history/delete", json={"match": "ls"}, headers=h).json()["runs"] == 2
    tid = filled.execute("SELECT text_id FROM cmd_texts WHERE cmd LIKE 'mysql%'").fetchone()[0]
    assert c.delete(f"/api/history/command/{tid}", headers=h).status_code == 200
    assert c.delete(f"/api/history/command/{tid}", headers=h).status_code == 404


def test_index_is_not_cached(cfg, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from recall.web import api

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>")
    monkeypatch.setattr(api, "DIST", dist)
    c = TestClient(api.create_app(cfg, background_indexer=False))
    assert c.get("/").headers["cache-control"] == "no-cache"


def test_tui_delete_needs_two_presses(cfg, conn, fake_lm):
    import asyncio

    from recall.tui.app import RecallApp

    add(conn, "mysql -p hunter2", ago=30)
    add(conn, "ls -la", ago=10)
    conn.commit()

    async def go():
        app = RecallApp(cfg, conn, "")
        async with app.run_test() as pilot:
            await pilot.pause(0.6)
            first = app.results[0].cmd
            await pilot.press("ctrl+d")
            await pilot.pause(0.1)
            assert count(conn, "commands") == 2  # armed only
            await pilot.press("ctrl+d")
            await pilot.pause(0.6)
            assert count(conn, "commands") == 1
            assert first not in [r.cmd for r in app.results]

    asyncio.run(go())
