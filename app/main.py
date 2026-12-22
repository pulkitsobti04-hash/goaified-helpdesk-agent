"""FastAPI server exposing Text Chat, Voice (STT/TTS) API, and interactive Helpdesk Web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.agent import HelpdeskAgent
from app.config import get_settings
from mcp_server.server import get_db

app = FastAPI(title="GoAified HR/IT Helpdesk AI Agent", version="1.0.0")
_agent: HelpdeskAgent | None = None

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"


def get_agent() -> HelpdeskAgent:
    global _agent
    if _agent is None:
        _agent = HelpdeskAgent(get_settings())
    return _agent


class AskRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)


@app.get("/", response_class=HTMLResponse)
async def serve_ui() -> HTMLResponse:
    return HTMLResponse(content=WEB_INDEX.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> dict[str, Any]:
    agent = get_agent()
    db = get_db()
    return {
        "status": "ok",
        "rag_indexed_chunks": agent.rag.collection.count(),
        "db_backend": db.backend,
        "mcp_stdio": agent.settings.use_mcp_stdio,
    }


@app.post("/api/chat")
async def chat(req: AskRequest) -> dict[str, Any]:
    return await get_agent().ask(req.query, channel="text")


@app.post("/api/voice/ask")
async def voice_ask(req: AskRequest) -> dict[str, Any]:
    """Voice endpoint: runs transcribed speech through the EXACT same LangGraph + Guardrails pipeline."""
    return await get_agent().ask(req.query, channel="voice")


@app.get("/api/tickets")
async def list_tickets() -> dict[str, Any]:
    try:
        rows = get_db().fetch_all(
            "SELECT ticket_id, employee_id, category, priority, summary, status, created_at::text AS created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 20",
            "SELECT ticket_id, employee_id, category, priority, summary, status, created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 20",
            (),
        )
        return {"tickets": rows}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
