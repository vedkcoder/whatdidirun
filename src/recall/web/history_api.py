"""History deletion endpoints. Guarded like the settings API (see settings_api.Access): custom header,
loopback Host, same-origin, and RECALL_SETTINGS_TOKEN when the server listens on a network address."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import forget
from ..config import Config
from .settings_api import Access


class SelectorIn(BaseModel):
    text_ids: list[int] | None = None
    repo: str | None = None
    since: float | None = None
    until: float | None = None
    match: str | None = None
    everything: bool = False

    def selector(self) -> forget.Selector:
        sel = forget.Selector(self.text_ids, self.repo or None, self.since, self.until, self.match or None, self.everything)
        if sel.is_empty():
            raise HTTPException(400, "choose what to delete")
        return sel


def router(cfg: Config, conn, lock: threading.Lock) -> APIRouter:
    access = Access(cfg)
    api = APIRouter(prefix="/api/history")

    def write(request: Request):
        access.check(request, write=True)

    @api.post("/preview", dependencies=[Depends(write)])
    def preview(body: SelectorIn):
        with lock:
            return forget.preview(conn, body.selector()).to_dict()

    @api.post("/delete", dependencies=[Depends(write)])
    def delete(body: SelectorIn):
        sel = body.selector()
        with lock:
            out = forget.delete(conn, cfg, sel)
        return out.to_dict()

    @api.delete("/command/{text_id}", dependencies=[Depends(write)])
    def delete_command(text_id: int):
        with lock:
            out = forget.delete(conn, cfg, forget.Selector(text_ids=[text_id]))
        if not out.runs:
            raise HTTPException(404, "unknown command")
        return out.to_dict()

    return api
