"""FastAPI backend for the React UI. Binds to localhost only (see cli.web)."""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..config import Config
from ..db import connect
from ..llm import LLMError
from ..query_parse import Filters
from ..search import Searcher

DIST = Path(__file__).parent / "dist"


class ExplainIn(BaseModel):
    cmd: str


def create_app(cfg: Config, background_indexer: bool = True) -> FastAPI:
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if background_indexer:
            threading.Thread(target=indexer, daemon=True, name="recall-indexer").start()
        yield
        stop.set()

    app = FastAPI(title="WhatdidIRun??", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)
    db = connect(cfg.db_path)
    searcher = Searcher(cfg, db)
    lock = threading.Lock()  # one sqlite connection shared across the threadpool

    def indexer():
        # Describe + embed new commands once a minute while the UI is running.
        from ..ingest import ingest

        conn = connect(cfg.db_path)
        while True:
            try:
                ingest(cfg, conn, wait=False)
            except Exception:  # noqa: BLE001 - never kill the thread
                pass
            if stop.wait(60):
                return

    @app.get("/api/search")
    def search(
        q: str = "",
        limit: int = Query(30, le=200),
        smart: bool = False,
        failed: bool | None = None,
        repo: str | None = None,
        cwd: str | None = None,
        since: float | None = None,
        until: float | None = None,
    ):
        with lock:
            resp = searcher.search(q, limit=limit, smart=smart, filters=Filters(since=since, until=until, failed=failed, repo=repo, cwd=cwd))
        return resp.to_dict()

    @app.get("/api/command/{text_id}")
    def command(text_id: int):
        with lock:
            res = searcher.fetch([text_id])
            if text_id not in res:
                raise HTTPException(404, "unknown command")
            return {"command": res[text_id].__dict__, "runs": searcher.runs(text_id)}

    @app.post("/api/explain")
    def explain(body: ExplainIn):
        try:
            return {"explanation": searcher.explain(body.cmd)}
        except LLMError as e:
            raise HTTPException(503, str(e)) from e

    @app.get("/api/stats")
    def stats():
        with lock:
            return searcher.stats()

    @app.get("/api/facets")
    def facets():
        with lock:
            repos, _dirs = searcher.known_locations()
        return {"repos": sorted(repos, key=str.lower)}

    def settings_changed():
        with lock:
            searcher.reload()

    from .settings_api import router as settings_router

    app.include_router(settings_router(cfg, settings_changed))

    from .history_api import router as history_router

    app.include_router(history_router(cfg, db, lock))

    @app.get("/api/health")
    def health():
        lm = searcher.lm
        ok = searcher.lm_available(ttl=5)
        try:
            embed_url, embed_model, embed_provider = lm.embed_spec.base_url, lm.embed_spec.model, lm.embed_spec.label
        except LLMError:
            embed_url = embed_model = ""
            embed_provider = "not configured"
        try:
            chat_provider = lm.chat_spec.label
        except LLMError:
            chat_provider = "not configured"
        return {
            "lmstudio": ok,  # 0.1 name: embeddings reachable
            "embed_ok": ok,
            "base_url": embed_url,
            "embed_model": embed_model,
            "embed_provider": embed_provider,
            "chat_provider": chat_provider,
            "llm_enabled": lm.llm_enabled,
        }

    if DIST.exists():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            f = (DIST / path).resolve()
            # index.html names the hashed asset files, so it must be revalidated: otherwise a browser can keep
            # showing the previous version's page after an upgrade.
            no_cache = {"Cache-Control": "no-cache"}
            if path and f.is_file() and DIST.resolve() in f.parents:
                return FileResponse(f, headers=no_cache)
            return FileResponse(DIST / "index.html", headers=no_cache)
    else:
        @app.get("/", include_in_schema=False)
        def no_ui():
            return {"error": "web UI not built — run `npm install && npm run build` in web/"}

    return app
