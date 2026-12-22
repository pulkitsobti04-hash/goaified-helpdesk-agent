"""FastAPI server exposing Text Chat, Voice (STT/TTS) API, and interactive Helpdesk Web UI."""

from __future__ import annotations

import time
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


@app.get("/api/overview")
async def overview() -> dict[str, Any]:
    """Read-only non-PII workspace snapshot for Knowledge Base & Directory views."""
    agent = get_agent()
    docs_dir = Path(agent.settings.docs_dir)
    docs = []
    if docs_dir.exists():
        for p in sorted(docs_dir.glob("*.md")):
            txt = p.read_text(encoding="utf-8")
            sections = [ln[3:].strip() for ln in txt.splitlines() if ln.startswith("## ")]
            title = next((ln[2:].strip() for ln in txt.splitlines() if ln.startswith("# ")), p.stem)
            docs.append({"filename": p.name, "title": title, "sections": sections, "chars": len(txt)})

    employees = get_db().fetch_all(
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               (annual_leave_total - annual_leave_used) AS annual_leave_remaining,
               (sick_leave_total - sick_leave_used) AS sick_leave_remaining,
               (casual_leave_total - casual_leave_used) AS casual_leave_remaining
        FROM employees ORDER BY employee_id
        """,
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               (annual_leave_total - annual_leave_used) AS annual_leave_remaining,
               (sick_leave_total - sick_leave_used) AS sick_leave_remaining,
               (casual_leave_total - casual_leave_used) AS casual_leave_remaining
        FROM employees ORDER BY employee_id
        """,
        (),
    )
    return {"documents": docs, "employees": employees}


@app.post("/api/chat")
async def chat(req: AskRequest) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = await get_agent().ask(req.query, channel="text")
    res["latency_ms"] = round((time.perf_counter() - t0) * 1000)
    return res


@app.post("/api/voice/ask")
async def voice_ask(req: AskRequest) -> dict[str, Any]:
    """Voice endpoint: runs transcribed speech through the EXACT same LangGraph + Guardrails pipeline."""
    t0 = time.perf_counter()
    res = await get_agent().ask(req.query, channel="voice")
    res["latency_ms"] = round((time.perf_counter() - t0) * 1000)
    return res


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
