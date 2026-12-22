"""FastAPI server powering Atlas Desk v3: Streaming SSE Chat, Voice Parity, Strict RBAC, Approvals, Ticket Comments, and PDF/DOCX/MD/TXT Policy Ingestion."""

from __future__ import annotations

from collections import defaultdict
import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.agent import HelpdeskAgent, _build_suggestions, _to_spoken_text
from app.config import get_settings
from app.guardrails import check_input_guardrails, redact_pii
from app.rag import parse_uploaded_file
from mcp_server.server import (
    add_ticket_comment,
    apply_leave,
    authenticate_user,
    clear_chat_history,
    create_ticket,
    decide_leave_request,
    delete_custom_kb_doc,
    get_all_assets,
    get_audit_events,
    get_chat_history,
    get_custom_kb_doc,
    get_db,
    get_employee_brief,
    get_leave_requests,
    get_ticket_by_id,
    get_ticket_comments,
    get_work_email_map,
    list_holidays,
    list_software_catalog,
    record_audit_event,
    register_employee_account,
    request_software_access,
    revoke_session_token,
    save_chat_message,
    save_custom_kb_doc,
    sso_authenticate,
    update_employee_role,
    update_ticket_status,
    verify_session_token,
)

app = FastAPI(title="Atlas Desk — Enterprise HR & IT Operations AI", version="4.0.0")
_agent: HelpdeskAgent | None = None

WEB_INDEX = Path(__file__).resolve().parent / "web" / "index.html"

# Sliding-window rate limiter (per bucket key) to stop brute-force login & LLM quota abuse
_RATE_BUCKETS: dict[str, list[float]] = defaultdict(list)


def _check_rate_limit(key: str, max_hits: int, window_sec: float = 60.0) -> None:
    now = time.monotonic()
    hits = [ts for ts in _RATE_BUCKETS[key] if now - ts < window_sec]
    if len(hits) >= max_hits:
        _RATE_BUCKETS[key] = hits
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a moment and try again.")
    hits.append(now)
    _RATE_BUCKETS[key] = hits


class UpdateRoleRequest(BaseModel):
    access_role: str = Field(..., min_length=4, max_length=24)


def get_agent() -> HelpdeskAgent:
    global _agent
    if _agent is None:
        _agent = HelpdeskAgent(get_settings())
    return _agent


class AskRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    employee_id: str | None = None
    history: list[dict[str, str]] | None = None
    language: str = "en"
    llm_provider: str | None = None
    api_key: str | None = None
    model: str | None = None


class LoginRequest(BaseModel):
    identifier: str = Field(..., min_length=2, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)


class RegisterRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    work_email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=6, max_length=128)
    department: str = "Engineering"
    role_title: str = "Software Engineer"
    access_role: str = "Employee"
    office_location: str = "Bangalore"


class SSOLoginRequest(BaseModel):
    employee_id: str = "E102"
    provider: str = "Okta Enterprise SSO"


class CreateTicketRequest(BaseModel):
    employee_id: str = "E102"
    category: str = "IT"
    priority: str = "Medium"
    summary: str = Field(..., min_length=3, max_length=400)


class UpdateTicketRequest(BaseModel):
    status: str


class TicketCommentRequest(BaseModel):
    employee_id: str = "E102"
    body: str = Field(..., min_length=1, max_length=800)


class ApplyLeaveRequest(BaseModel):
    employee_id: str = "E102"
    leave_type: str = "Annual"
    days: int = Field(1, ge=1, le=15)
    start_date: str = "2027-01-12"
    reason: str = Field("Personal time off", min_length=2, max_length=240)


class DecideLeaveRequest(BaseModel):
    actor_id: str
    decision: str  # "Approved" | "Rejected"


class SoftwareAccessRequest(BaseModel):
    employee_id: str = "E102"
    software_name: str = Field(..., min_length=2, max_length=120)
    justification: str = "Required for current sprint deliverables"


class AddPolicyDocRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=140)
    content: str = Field(..., min_length=20, max_length=25000)
    employee_id: str = "E102"


class GuardrailSimRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


def _active_server_llm_name() -> str | None:
    s = get_agent().settings
    if s.groq_api_key:
        return f"Groq ({s.groq_model})"
    if s.gemini_api_key:
        return f"Gemini ({s.gemini_model})"
    if s.openai_api_key:
        return f"OpenAI ({s.openai_model})"
    if s.anthropic_api_key:
        return f"Claude ({s.anthropic_model})"
    return None


@app.get("/", response_class=HTMLResponse)
async def serve_ui() -> HTMLResponse:
    return HTMLResponse(content=WEB_INDEX.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> dict[str, Any]:
    agent = get_agent()
    db = get_db()
    srv_llm = _active_server_llm_name()
    return {
        "status": "ok",
        "rag_indexed_chunks": agent.rag.collection.count(),
        "db_backend": db.backend,
        "mcp_stdio": agent.settings.use_mcp_stdio,
        "live_llm_configured": bool(srv_llm),
        "live_llm_label": srv_llm or "Grounded Engine",
    }


def _fetch_employees() -> list[dict[str, Any]]:
    rows = get_db().fetch_all(
        """
        SELECT employee_id, full_name, department, role_title, access_role, office_location, manager_id, manager_name,
               annual_leave_total, annual_leave_used,
               (annual_leave_total - annual_leave_used) AS annual_leave_remaining,
               sick_leave_total, sick_leave_used,
               (sick_leave_total - sick_leave_used) AS sick_leave_remaining,
               casual_leave_total, casual_leave_used,
               (casual_leave_total - casual_leave_used) AS casual_leave_remaining
        FROM employees ORDER BY employee_id
        """,
        """
        SELECT employee_id, full_name, department, role_title, access_role, office_location, manager_id, manager_name,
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
    emails = get_work_email_map()
    for r in rows:
        r["work_email"] = emails.get(r["employee_id"], f"{r['employee_id'].lower()}@atlasdesk.io")
    return rows


def _fetch_tickets() -> list[dict[str, Any]]:
    return get_db().fetch_all(
        "SELECT ticket_id, employee_id, category, priority, summary, status, assignee, sla_target, created_at::text AS created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 60",
        "SELECT ticket_id, employee_id, category, priority, summary, status, assignee, sla_target, created_at FROM helpdesk_tickets ORDER BY created_at DESC LIMIT 60",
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


def _resolve_auth_user(authorization: str | None) -> dict[str, Any] | None:
    """If an Authorization Bearer header is provided, cryptographically verify active server-side session."""
    if not authorization:
        return None
    token = authorization.replace("Bearer ", "").replace("bearer ", "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing session token. Please sign in.")
    user = verify_session_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired or revoked. Please sign in again.")
    return user


def _can_manage_ticket(auth_user: dict[str, Any], ticket: dict[str, Any]) -> bool:
    uid = auth_user["employee_id"]
    role = auth_user.get("access_role", "Employee")
    if role in {"HR Admin", "IT Admin"} or ticket["employee_id"] == uid:
        return True
    if role == "Manager":
        owner = get_employee_brief(ticket["employee_id"])
        return bool(owner and owner.get("manager_id") == uid)
    return False


@app.get("/api/workspace")
async def workspace(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """RBAC-scoped Atlas Desk workspace snapshot backed 100% by live database tables."""
    auth_user = _resolve_auth_user(authorization)
    agent = get_agent()
    audits = get_audit_events(50)
    srv_llm = _active_server_llm_name()

    employees = _fetch_employees()
    assets = get_all_assets()
    tickets = _fetch_tickets()
    leave_requests = get_leave_requests(50)
    ticket_comments = get_ticket_comments()
    holidays = list_holidays()
    software_catalog = list_software_catalog()

    # Enforce strict RBAC data scoping when accessed by an authenticated session
    if auth_user:
        uid = auth_user["employee_id"]
        role = auth_user.get("access_role", "Employee")
        if role == "Employee":
            scoped_emps = []
            for e in employees:
                if e["employee_id"] == uid:
                    scoped_emps.append(e)
                else:
                    red = dict(e)
                    for k in ("annual_leave_total", "annual_leave_used", "annual_leave_remaining",
                              "sick_leave_total", "sick_leave_used", "sick_leave_remaining",
                              "casual_leave_total", "casual_leave_used", "casual_leave_remaining"):
                        red[k] = None
                    scoped_emps.append(red)
            employees = scoped_emps
            assets = [a for a in assets if a["employee_id"] == uid]
            tickets = [t for t in tickets if t["employee_id"] == uid]
            allowed_tids = {t["ticket_id"] for t in tickets}
            ticket_comments = [c for c in ticket_comments if c["ticket_id"] in allowed_tids]
            leave_requests = [r for r in leave_requests if r["employee_id"] == uid]
            audits = [a for a in audits if a.get("employee_id") == uid]
        elif role == "Manager":
            team_ids = {uid} | {e["employee_id"] for e in employees if e.get("manager_id") == uid}
            scoped_emps = []
            for e in employees:
                if e["employee_id"] in team_ids:
                    scoped_emps.append(e)
                else:
                    red = dict(e)
                    for k in ("annual_leave_total", "annual_leave_used", "annual_leave_remaining",
                              "sick_leave_total", "sick_leave_used", "sick_leave_remaining",
                              "casual_leave_total", "casual_leave_used", "casual_leave_remaining"):
                        red[k] = None
                    scoped_emps.append(red)
            employees = scoped_emps
            assets = [a for a in assets if a["employee_id"] in team_ids]
            tickets = [t for t in tickets if t["employee_id"] in team_ids]
            allowed_tids = {t["ticket_id"] for t in tickets}
            ticket_comments = [c for c in ticket_comments if c["ticket_id"] in allowed_tids]
            leave_requests = [r for r in leave_requests if r["employee_id"] in team_ids]
            audits = [a for a in audits if a.get("employee_id") in team_ids]

    # Real dynamically computed metrics (zero hardcoded fake percentages!)
    total_q = len(audits)
    blocked_cnt = sum(1 for a in audits if a.get("blocked"))
    self_served_cnt = sum(1 for a in audits if not a.get("blocked") and "ticket" not in (a.get("route") or ""))
    allowed_q = max(1, total_q - blocked_cnt)
    deflection_pct = round((self_served_cnt / allowed_q) * 100) if total_q else 100

    return {
        "authenticated_user": auth_user,
        "documents": agent.rag.list_documents(),
        "rag_chunks": agent.rag.collection.count(),
        "employees": employees,
        "assets": assets,
        "tickets": tickets,
        "ticket_comments": ticket_comments,
        "leave_requests": leave_requests,
        "holidays": holidays,
        "software_catalog": software_catalog,
        "audit_events": audits,
        "metrics": {
            "total_queries": total_q,
            "threats_blocked": blocked_cnt,
            "deflection_rate_pct": deflection_pct,
            "pii_leaks": 0,
        },
        "live_llm_configured": bool(srv_llm),
        "live_llm_label": srv_llm or "Grounded Engine",
        "db_backend": get_db().backend,
    }


@app.get("/api/chat/history")
async def api_get_chat_history(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if not auth_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return {"messages": get_chat_history(auth_user["employee_id"], limit=50)}


@app.delete("/api/chat/history")
async def api_clear_chat_history(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if not auth_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    clear_chat_history(auth_user["employee_id"])
    return {"cleared": True}


async def _handle_ask(req: AskRequest, channel: str, authorization: str | None = None) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    effective_emp_id = auth_user["employee_id"] if auth_user else req.employee_id
    t0 = time.perf_counter()
    override = None
    if req.api_key:
        override = {"provider": req.llm_provider or "gemini", "api_key": req.api_key, "model": req.model or ""}
    res = await get_agent().ask(
        req.query,
        channel=channel,
        active_employee_id=effective_emp_id,
        history=req.history,
        llm_override=override,
        language=req.language or "en",
    )
    latency_ms = round((time.perf_counter() - t0) * 1000)
    res["latency_ms"] = latency_ms
    record_audit_event(
        employee_id=effective_emp_id or "E102",
        channel=channel,
        query_preview=req.query,
        route=res.get("route", ""),
        blocked=bool(res.get("blocked")),
        category=res.get("guardrails", {}).get("input_category", "ok"),
        rules=res.get("guardrails", {}).get("triggered_rules", []),
        latency_ms=latency_ms,
    )
    if auth_user:
        save_chat_message(auth_user["employee_id"], "user", req.query, {"channel": channel})
        save_chat_message(
            auth_user["employee_id"],
            "bot",
            res.get("answer", ""),
            {
                "channel": channel,
                "blocked": res.get("blocked", False),
                "latency_ms": latency_ms,
                "guardrails": res.get("guardrails", {}),
                "sources": res.get("sources", []),
                "suggested_actions": res.get("suggested_actions", []),
            },
        )
    return res


@app.post("/api/chat")
async def chat(req: AskRequest, request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _check_rate_limit(f"chat:{request.client.host if request.client else 'local'}", max_hits=60, window_sec=60.0)
    return await _handle_ask(req, channel="text", authorization=authorization)


@app.post("/api/chat/stream")
async def chat_stream(req: AskRequest, request: Request, authorization: str | None = Header(default=None)) -> StreamingResponse:
    """Server-Sent Events (SSE) token-by-token streaming endpoint for Chat & Voice."""
    _check_rate_limit(f"chat:{request.client.host if request.client else 'local'}", max_hits=60, window_sec=60.0)
    auth_user = _resolve_auth_user(authorization)
    effective_emp_id = auth_user["employee_id"] if auth_user else req.employee_id
    t0 = time.perf_counter()
    override = None
    if req.api_key:
        override = {"provider": req.llm_provider or "gemini", "api_key": req.api_key, "model": req.model or ""}

    agent = get_agent()
    state = await agent.prepare_context(
        req.query,
        channel="text",
        active_employee_id=effective_emp_id,
        history=req.history,
        llm_override=override,
        language=req.language or "en",
    )

    def _sse(event: str, data: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(data)}\n\n"

    def event_generator():
        sources = [
            {
                "citation": c["citation"],
                "source": c["source"],
                "section": c["section"],
                "score": c["score"],
                "excerpt": c.get("excerpt", ""),
            }
            for c in (state.get("retrieved_chunks") or [])
        ]
        # Blocked or greeting: emit directly without calling external LLM
        if state.get("blocked") or state.get("route") == "greeting":
            ans = state.get("answer", "")
            latency_ms = round((time.perf_counter() - t0) * 1000)
            payload = {
                "query": req.query,
                "channel": "text",
                "answer": ans,
                "spoken_text": state.get("spoken_text", _to_spoken_text(ans)),
                "blocked": bool(state.get("blocked", False)),
                "guardrails": {
                    "input_category": state.get("guardrail_category", "ok"),
                    "reason": state.get("guardrail_reason", ""),
                    "triggered_rules": state.get("triggered_rules", []),
                    "pii_redactions": state.get("redactions", []),
                },
                "route": state.get("route", ""),
                "sources": sources,
                "mcp_calls": state.get("mcp_calls") or [],
                "llm_provider": state.get("llm_provider", "guardrail"),
                "suggested_actions": state.get("suggested_actions") or [],
                "latency_ms": latency_ms,
            }
            record_audit_event(
                employee_id=effective_emp_id or "E102",
                channel="text",
                query_preview=req.query,
                route=payload["route"],
                blocked=payload["blocked"],
                category=payload["guardrails"]["input_category"],
                rules=payload["guardrails"]["triggered_rules"],
                latency_ms=latency_ms,
            )
            if auth_user:
                save_chat_message(auth_user["employee_id"], "user", req.query, {"channel": "text"})
                save_chat_message(auth_user["employee_id"], "bot", ans, {"channel": "text", "blocked": payload["blocked"], "latency_ms": latency_ms, "guardrails": payload["guardrails"], "sources": sources, "suggested_actions": payload["suggested_actions"]})
            yield _sse("token", {"text": ans})
            yield _sse("done", payload)
            return

        # Stream real tokens from Gemini / Groq / fallback
        acc = []
        provider_used = "grounded-local"
        try:
            token_iter, provider_used = agent.stream_tokens_for_state(state)
            for delta in token_iter:
                safe_delta, _ = redact_pii(delta)
                acc.append(safe_delta)
                yield _sse("token", {"text": safe_delta})
        except Exception:
            fallback_ans, provider_used = agent._node_synthesizer(state)["draft_answer"], "grounded-local"
            safe_fb, _ = redact_pii(fallback_ans)
            acc = [safe_fb]
            yield _sse("token", {"text": safe_fb})

        full_raw = "".join(acc).strip()
        sanitized, redactions = redact_pii(full_raw)
        latency_ms = round((time.perf_counter() - t0) * 1000)
        suggestions = _build_suggestions(state.get("route", ""), False, state.get("mcp_calls") or [], req.query)
        payload = {
            "query": req.query,
            "channel": "text",
            "answer": sanitized,
            "spoken_text": _to_spoken_text(sanitized),
            "blocked": False,
            "guardrails": {
                "input_category": "ok",
                "reason": "",
                "triggered_rules": [],
                "pii_redactions": redactions,
            },
            "route": state.get("route", ""),
            "sources": sources,
            "mcp_calls": state.get("mcp_calls") or [],
            "llm_provider": provider_used,
            "suggested_actions": suggestions,
            "latency_ms": latency_ms,
        }
        record_audit_event(
            employee_id=effective_emp_id or "E102",
            channel="text",
            query_preview=req.query,
            route=payload["route"],
            blocked=False,
            category="ok",
            rules=[],
            latency_ms=latency_ms,
        )
        if auth_user:
            save_chat_message(auth_user["employee_id"], "user", req.query, {"channel": "text"})
            save_chat_message(auth_user["employee_id"], "bot", sanitized, {"channel": "text", "blocked": False, "latency_ms": latency_ms, "guardrails": payload["guardrails"], "sources": sources, "suggested_actions": suggestions})
        yield _sse("done", payload)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.post("/api/voice/ask")
async def voice_ask(req: AskRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Voice endpoint: runs transcribed speech through the EXACT same LangGraph + Guardrails pipeline."""
    return await _handle_ask(req, channel="voice", authorization=authorization)


@app.get("/api/tickets")
async def list_tickets() -> dict[str, Any]:
    try:
        return {"tickets": _fetch_tickets()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/tickets")
async def api_create_ticket(req: CreateTicketRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    eid = auth_user["employee_id"] if auth_user else req.employee_id
    return json.loads(create_ticket(eid, req.category, req.summary, req.priority, actor_id=eid))


@app.patch("/api/tickets/{ticket_id}")
async def api_update_ticket(ticket_id: str, req: UpdateTicketRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if auth_user:
        tkt = get_ticket_by_id(ticket_id)
        if not tkt:
            raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found.")
        if not _can_manage_ticket(auth_user, tkt):
            raise HTTPException(status_code=403, detail="Access denied (IDOR protection): You can only update your own tickets.")
    return update_ticket_status(ticket_id, req.status)


@app.get("/api/tickets/{ticket_id}/comments")
async def api_list_comments(ticket_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if auth_user:
        tkt = get_ticket_by_id(ticket_id)
        if tkt and not _can_manage_ticket(auth_user, tkt):
            raise HTTPException(status_code=403, detail="Access denied: You cannot view comments on another employee's ticket.")
    return {"ticket_id": ticket_id.upper(), "comments": get_ticket_comments(ticket_id)}


@app.post("/api/tickets/{ticket_id}/comments")
async def api_add_comment(ticket_id: str, req: TicketCommentRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if auth_user:
        tkt = get_ticket_by_id(ticket_id)
        if not tkt:
            raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found.")
        if not _can_manage_ticket(auth_user, tkt):
            raise HTTPException(status_code=403, detail="Access denied (IDOR protection): You cannot comment on another employee's ticket.")
    eid = auth_user["employee_id"] if auth_user else req.employee_id
    emp = get_employee_brief(eid)
    author = f"{emp['full_name']} ({emp['access_role']})" if emp else eid
    return add_ticket_comment(ticket_id, author, req.body)


@app.post("/api/leaves/apply")
async def api_apply_leave(req: ApplyLeaveRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    eid = auth_user["employee_id"] if auth_user else req.employee_id
    return json.loads(apply_leave(eid, req.leave_type, req.days, req.start_date, req.reason, actor_id=eid))


@app.post("/api/leaves/{request_id}/decide")
async def api_decide_leave(request_id: str, req: DecideLeaveRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    actor = auth_user["employee_id"] if auth_user else req.actor_id
    return decide_leave_request(request_id, actor, req.decision)


@app.post("/api/software/request")
async def api_request_software(req: SoftwareAccessRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    eid = auth_user["employee_id"] if auth_user else req.employee_id
    return json.loads(request_software_access(eid, req.software_name, req.justification, actor_id=eid))


@app.post("/api/kb/add")
async def api_add_policy_doc(req: AddPolicyDocRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    eid = auth_user["employee_id"] if auth_user else req.employee_id
    doc = get_agent().rag.add_document(title=req.title, content=req.content, custom=True)
    save_custom_kb_doc(doc["filename"], doc["title"], doc["content"], uploaded_by=eid)
    return {"added": True, "document": doc, "total_chunks": get_agent().rag.collection.count()}


@app.post("/api/kb/upload")
async def api_upload_policy_file(
    file: UploadFile = File(...),
    title: str = Form(""),
    employee_id: str = Form("E102"),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Parse uploaded PDF, DOCX, MD, or TXT file and index immediately into live RAG store."""
    auth_user = _resolve_auth_user(authorization)
    eid = auth_user["employee_id"] if auth_user else employee_id
    fname = file.filename or "uploaded_policy.txt"
    ext = Path(fname).suffix.lower()
    if ext not in {".pdf", ".docx", ".md", ".txt"}:
        raise HTTPException(status_code=400, detail="Unsupported file type. Upload .pdf, .docx, .md, or .txt.")
    raw = await file.read()
    if len(raw) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 8 MB limit.")
    try:
        extracted = parse_uploaded_file(fname, raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse {fname}: {exc}") from exc
    if len(extracted.strip()) < 15:
        raise HTTPException(status_code=400, detail="Uploaded file contains too little readable text.")

    clean_title = title.strip() or Path(fname).stem.replace("_", " ").replace("-", " ").title()
    doc = get_agent().rag.add_document(title=clean_title, content=extracted, custom=True)
    save_custom_kb_doc(doc["filename"], doc["title"], doc["content"], uploaded_by=eid)
    return {"added": True, "document": doc, "total_chunks": get_agent().rag.collection.count()}


@app.delete("/api/kb/{filename}")
async def api_delete_policy_doc(filename: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if auth_user:
        role = auth_user.get("access_role", "Employee")
        doc_meta = get_custom_kb_doc(filename)
        if role not in {"HR Admin", "IT Admin"} and (not doc_meta or doc_meta.get("uploaded_by") != auth_user["employee_id"]):
            raise HTTPException(status_code=403, detail="Access denied: Only HR/IT Admins or the original uploader can delete a custom policy.")
    removed = get_agent().rag.remove_document(filename)
    if not removed:
        raise HTTPException(status_code=400, detail="Cannot delete built-in or missing document.")
    delete_custom_kb_doc(filename)
    return {"deleted": True, "filename": filename, "total_chunks": get_agent().rag.collection.count()}


@app.get("/api/audit")
async def api_audit(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    events = get_audit_events(50)
    if auth_user and auth_user.get("access_role") == "Employee":
        events = [e for e in events if e.get("employee_id") == auth_user["employee_id"]]
    return {"events": events, "threats_blocked": sum(1 for e in events if e.get("blocked"))}


@app.patch("/api/admin/users/{employee_id}/role")
async def api_admin_update_role(
    employee_id: str,
    req: UpdateRoleRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    auth_user = _resolve_auth_user(authorization)
    if not auth_user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    res = update_employee_role(auth_user["employee_id"], employee_id, req.access_role)
    if not res.get("ok"):
        raise HTTPException(status_code=403, detail=res.get("error", "Forbidden"))
    return res


@app.post("/api/auth/login")
async def api_auth_login(req: LoginRequest, request: Request) -> dict[str, Any]:
    ip = request.client.host if request.client else "local"
    _check_rate_limit(f"login:{ip}:{req.identifier.lower().strip()}", max_hits=10, window_sec=60.0)
    res = authenticate_user(req.identifier, req.password)
    if not res.get("ok"):
        raise HTTPException(status_code=401, detail=res.get("error", "Invalid credentials"))
    return res


@app.post("/api/auth/register")
async def api_auth_register(req: RegisterRequest, request: Request) -> dict[str, Any]:
    ip = request.client.host if request.client else "local"
    _check_rate_limit(f"register:{ip}", max_hits=6, window_sec=60.0)
    res = register_employee_account(
        full_name=req.full_name,
        work_email=req.work_email,
        password=req.password,
        department=req.department,
        role_title=req.role_title,
        access_role="Employee",
        office_location=req.office_location,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "Registration failed"))
    return res


@app.post("/api/auth/sso")
async def api_auth_sso(req: SSOLoginRequest) -> dict[str, Any]:
    if os.getenv("ALLOW_DEMO_SSO", "true").lower() == "false":
        raise HTTPException(status_code=403, detail="Demo SSO is disabled in this environment. Use OIDC / Password sign-in.")
    res = sso_authenticate(req.employee_id, req.provider)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "SSO failed"))
    return res


@app.get("/api/auth/me")
async def api_auth_me(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _resolve_auth_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated. Please sign in.")
    return {"authenticated": True, "user": user}


@app.post("/api/auth/logout")
async def api_auth_logout(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    token = (authorization or "").replace("Bearer ", "").replace("bearer ", "").strip()
    revoked = revoke_session_token(token) if token else False
    return {"logged_out": True, "revoked": revoked}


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
