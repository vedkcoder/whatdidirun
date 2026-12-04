"""History deletion endpoints. Every request must:
  - carry `X-Recall-Request: 1` (browsers can't add it cross-site without a CORS preflight, which this server never approves),
  - name a loopback Host (defeats DNS rebinding) and not come from a foreign Origin.
When the server listens on a network address, deletion is refused unless RECALL_SETTINGS_TOKEN is set and sent as `X-Recall-Token`."""

from __future__ import annotations

import hmac
import os
import threading
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import forget
from ..config import Config

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _host_only(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def check_request(cfg: Config, request: Request) -> None:
    if request.headers.get("x-recall-request") != "1":
        raise HTTPException(403, "missing X-Recall-Request header")
    host = _host_only(request.headers.get("host", ""))
    origin = request.headers.get("origin")
    if origin and origin != "null" and _host_only(urlparse(origin).netloc) != host:
        raise HTTPException(403, "cross-origin request refused")
    token = os.environ.get("RECALL_SETTINGS_TOKEN", "")
    if token:
        if not hmac.compare_digest(request.headers.get("x-recall-token", ""), token):
            raise HTTPException(401, "token required (RECALL_SETTINGS_TOKEN)")
    elif _host_only(cfg.web_host or "127.0.0.1") not in LOOPBACK:
        raise HTTPException(403, "deleting is turned off while the server listens on the network; set RECALL_SETTINGS_TOKEN")
    elif host not in LOOPBACK:
        raise HTTPException(403, f"unexpected Host {host!r}")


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
    api = APIRouter(prefix="/api/history")

    def write(request: Request):
        check_request(cfg, request)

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
