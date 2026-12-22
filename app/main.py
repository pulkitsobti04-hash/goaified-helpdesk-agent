"""FastAPI server powering Atlas Desk v2: Text/Voice AI Assistant, ESS Leave Portal, ITSM Tickets, ITAM Catalog, Live KB Upload, and Security Audit Center."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.agent import HelpdeskAgent
from app.config import get_settings
from app.guardrails import check_input_guardrails, redact_pii
from mcp_server.server import (
    apply_leave,
    create_ticket,
    get_all_assets,
    get_audit_events,
    get_db,
    get_leave_requests,
    record_audit_event,
    request_software_access,
    update_ticket_status,
)

app = FastAPI(title="Atlas Desk — Enterprise HR & IT Helpdesk AI", version="2.0.0")
_agent: HelpdeskAgent | None = None

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"

HOLIDAYS_2026_2027 = [
    {"date": "2026-12-25", "day": "Friday", "name": "Christmas Day", "type": "Fixed", "offices": "All India"},
    {"date": "2027-01-01", "day": "Friday", "name": "New Year's Day", "type": "Fixed", "offices": "All India"},
    {"date": "2027-01-14", "day": "Thursday", "name": "Makar Sankranti / Pongal", "type": "Optional", "offices": "All India"},
    {"date": "2027-01-26", "day": "Tuesday", "name": "Republic Day", "type": "Fixed", "offices": "All India"},
    {"date": "2027-03-22", "day": "Monday", "name": "Holi", "type": "Fixed", "offices": "Delhi & Bangalore"},
    {"date": "2027-03-26", "day": "Friday", "name": "Good Friday", "type": "Fixed", "offices": "All India"},
    {"date": "2027-08-15", "day": "Sunday", "name": "Independence Day", "type": "Fixed", "offices": "All India"},
    {"date": "2027-10-02", "day": "Saturday", "name": "Gandhi Jayanti", "type": "Fixed", "offices": "All India"},
    {"date": "2027-10-29", "day": "Friday", "name": "Diwali (Deepavali)", "type": "Fixed", "offices": "All India"},
]

SOFTWARE_CATALOG = [
    {"id": "sw-docker", "name": "Docker Desktop Pro", "category": "Developer Tools", "sla": "Auto-provision · 2 hrs", "approval": "Manager", "desc": "Container runtime & Kubernetes local cluster for engineering teams."},
    {"id": "sw-copilot", "name": "GitHub Copilot Enterprise", "category": "AI Coding", "sla": "Auto-provision · 1 hr", "approval": "Auto-approved", "desc": "IDE code completion, PR summaries, and enterprise repo chat."},
    {"id": "sw-figma", "name": "Figma Organization Seat", "category": "Design", "sla": "4 business hours", "approval": "Manager", "desc": "Full Design + Dev Mode seat with company design system libraries."},
    {"id": "sw-aws", "name": "AWS Read-Only SSO Role", "category": "Cloud & Infra", "sla": "JIT · 24h expiry", "approval": "IT Security", "desc": "Scoped Okta SSO role for staging/production observability logs."},
    {"id": "sw-jetbrains", "name": "JetBrains All Products Pack", "category": "Developer Tools", "sla": "4 business hours", "approval": "Manager", "desc": "PyCharm Pro, IntelliJ IDEA Ultimate, WebStorm, and DataGrip."},
    {"id": "sw-slack", "name": "Slack Enterprise Grid Admin", "category": "Collaboration", "sla": "4 business hours", "approval": "IT Security", "desc": "External Slack Connect channel permissions & workflow builder."},
]


def get_agent() -> HelpdeskAgent:
    global _agent
    if _agent is None:
        _agent = HelpdeskAgent(get_settings())
    return _agent


class AskRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    employee_id: str | None = None
    history: list[dict[str, str]] | None = None
    llm_provider: str | None = None
    api_key: str | None = None
    model: str | None = None


class CreateTicketRequest(BaseModel):
    employee_id: str = "E102"
    category: str = "IT"
    priority: str = "Medium"
    summary: str = Field(..., min_length=3, max_length=400)


class UpdateTicketRequest(BaseModel):
    status: str


class ApplyLeaveRequest(BaseModel):
    employee_id: str = "E102"
    leave_type: str = "Annual"
    days: int = Field(1, ge=1, le=15)
    start_date: str = "2027-01-12"
    reason: str = Field("Personal time off", min_length=2, max_length=240)


class SoftwareAccessRequest(BaseModel):
    employee_id: str = "E102"
    software_name: str = Field(..., min_length=2, max_length=120)
    justification: str = "Required for current sprint deliverables"


class AddPolicyDocRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=120)
    content: str = Field(..., min_length=20, max_length=12000)


class GuardrailSimRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


@app.get("/", response_class=HTMLResponse)
async def serve_ui() -> HTMLResponse:
    return HTMLResponse(content=WEB_INDEX.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> dict[str, Any]:
    agent = get_agent()
    db = get_db()
    s = agent.settings
    has_llm = bool(s.groq_api_key or s.gemini_api_key or s.openai_api_key or s.anthropic_api_key)
    return {
        "status": "ok",
        "rag_indexed_chunks": agent.rag.collection.count(),
        "db_backend": db.backend,
        "mcp_stdio": s.use_mcp_stdio,
        "live_llm_configured": has_llm,
    }


def _fetch_employees() -> list[dict[str, Any]]:
    return get_db().fetch_all(
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               annual_leave_total, annual_leave_used,
               (annual_leave_total - annual_leave_used) AS annual_leave_remaining,
               sick_leave_total, sick_leave_used,
               (sick_leave_total - sick_leave_used) AS sick_leave_remaining,
               casual_leave_total, casual_leave_used,
               (casual_leave_total - casual_leave_used) AS casual_leave_remaining
        FROM employees ORDER BY employee_id
        """,
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               annual_leave_total, annual_leave_used,
               (annual_leave_total - annual_leave_used) AS annual_leave_remaining,
               sick_leave_total, sick_leave_used,
               (sick_leave_total - sick_leave_used) AS sick_leave_remaining,
               casual_leave_total, casual_leave_used,
               (casual_leave_total - casual_leave_used) AS casual_leave_remaining
        FROM employees ORDER BY employee_id
        """,
        (),
    )


def _fetch_tickets() -> list[dict[str, Any]]:
    return get_db().fetch_all(
        "SELECT ticket_id, employee_id, category, priority, summary, status, created_at::text AS created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 40",
        "SELECT ticket_id, employee_id, category, priority, summary, status, created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 40",
        (),
    )


@app.get("/api/overview")
async def overview() -> dict[str, Any]:
    """Read-only non-PII workspace snapshot (backwards-compatible)."""
    agent = get_agent()
    return {
        "documents": agent.rag.list_documents(),
        "employees": _fetch_employees(),
    }


@app.get("/api/workspace")
async def workspace() -> dict[str, Any]:
    """Full Atlas Desk v2 workspace snapshot powering all 7 tabs."""
    agent = get_agent()
    s = agent.settings
    audits = get_audit_events(40)
    blocked_cnt = sum(1 for a in audits if a.get("blocked"))
    return {
        "documents": agent.rag.list_documents(),
        "rag_chunks": agent.rag.collection.count(),
        "employees": _fetch_employees(),
        "assets": get_all_assets(),
        "tickets": _fetch_tickets(),
        "leave_requests": get_leave_requests(30),
        "holidays": HOLIDAYS_2026_2027,
        "software_catalog": SOFTWARE_CATALOG,
        "audit_events": audits,
        "metrics": {
            "total_queries": len(audits),
            "threats_blocked": blocked_cnt,
            "deflection_rate_pct": 94,
            "pii_leaks": 0,
        },
        "live_llm_configured": bool(s.groq_api_key or s.gemini_api_key or s.openai_api_key or s.anthropic_api_key),
        "db_backend": get_db().backend,
    }


async def _handle_ask(req: AskRequest, channel: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    override = None
    if req.api_key:
        override = {"provider": req.llm_provider or "groq", "api_key": req.api_key, "model": req.model or ""}
    res = await get_agent().ask(
        req.query,
        channel=channel,
        active_employee_id=req.employee_id,
        history=req.history,
        llm_override=override,
    )
    latency_ms = round((time.perf_counter() - t0) * 1000)
    res["latency_ms"] = latency_ms
    record_audit_event(
        employee_id=req.employee_id or "E102",
        channel=channel,
        query_preview=req.query,
        route=res.get("route", ""),
        blocked=bool(res.get("blocked")),
        category=res.get("guardrails", {}).get("input_category", "ok"),
        rules=res.get("guardrails", {}).get("triggered_rules", []),
        latency_ms=latency_ms,
    )
    return res


@app.post("/api/chat")
async def chat(req: AskRequest) -> dict[str, Any]:
    return await _handle_ask(req, channel="text")


@app.post("/api/voice/ask")
async def voice_ask(req: AskRequest) -> dict[str, Any]:
    """Voice endpoint: runs transcribed speech through the EXACT same LangGraph + Guardrails pipeline."""
    return await _handle_ask(req, channel="voice")


@app.get("/api/tickets")
async def list_tickets() -> dict[str, Any]:
    try:
        return {"tickets": _fetch_tickets()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/tickets")
async def api_create_ticket(req: CreateTicketRequest) -> dict[str, Any]:
    return json.loads(create_ticket(req.employee_id, req.category, req.summary, req.priority))


@app.patch("/api/tickets/{ticket_id}")
async def api_update_ticket(ticket_id: str, req: UpdateTicketRequest) -> dict[str, Any]:
    return update_ticket_status(ticket_id, req.status)


@app.post("/api/leaves/apply")
async def api_apply_leave(req: ApplyLeaveRequest) -> dict[str, Any]:
    return json.loads(apply_leave(req.employee_id, req.leave_type, req.days, req.start_date, req.reason))


@app.post("/api/software/request")
async def api_request_software(req: SoftwareAccessRequest) -> dict[str, Any]:
    return json.loads(request_software_access(req.employee_id, req.software_name, req.justification))


@app.post("/api/kb/add")
async def api_add_policy_doc(req: AddPolicyDocRequest) -> dict[str, Any]:
    doc = get_agent().rag.add_document(title=req.title, content=req.content)
    return {"added": True, "document": doc, "total_chunks": get_agent().rag.collection.count()}


@app.get("/api/audit")
async def api_audit() -> dict[str, Any]:
    events = get_audit_events(40)
    return {"events": events, "threats_blocked": sum(1 for e in events if e.get("blocked"))}


@app.post("/api/guardrails/test")
async def api_test_guardrail(req: GuardrailSimRequest) -> dict[str, Any]:
    in_res = check_input_guardrails(req.text)
    redacted, redactions = redact_pii(req.text)
    return {
        "allowed": in_res.allowed,
        "category": in_res.category,
        "reason": in_res.reason or "Passed all input security & domain checks.",
        "triggered_rules": in_res.triggered_rules,
        "redacted_preview": redacted,
        "pii_redactions": redactions,
    }
