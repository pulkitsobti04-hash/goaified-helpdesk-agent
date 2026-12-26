"""LangGraph HR/IT Helpdesk AI Agent: Strict RBAC, Compound Multi-Tool/RAG Routing, Hinglish & Multi-Turn Memory."""

from __future__ import annotations

import re
from typing import Any, Iterator, TypedDict

from langgraph.graph import END, START, StateGraph

from app.config import Settings, get_settings
from app.guardrails import FOLLOWUP_KEYWORDS, GREETING_PATTERN, check_input_guardrails, redact_pii
from app.llm import _build_user_prompt, _resolve_provider, stream_gemini_tokens, synthesize_answer
from app.mcp_client import call_mcp_tool
from app.notifications import dispatch_notification
from app.rag import PolicyChunk, PolicyVectorStore
from mcp_server.server import (
    check_rbac_access,
    create_pending_mcp_action,
    get_employee_brief,
    get_tool_policy,
    list_custom_kb_docs,
    record_knowledge_gap,
)


class AgentState(TypedDict, total=False):
    query: str
    effective_query: str
    channel: str  # "text" | "voice"
    language: str  # "en" | "hi" | "hinglish" | "es" | "fr" | "de"
    active_employee_id: str | None
    history: list[dict[str, str]]
    llm_override: dict[str, str] | None
    blocked: bool
    guardrail_category: str
    guardrail_reason: str
    triggered_rules: list[str]
    route: str
    employee_id: str | None
    retrieved_chunks: list[dict[str, Any]]
    mcp_calls: list[dict[str, Any]]
    draft_answer: str
    answer: str
    spoken_text: str
    redactions: list[str]
    llm_provider: str
    suggested_actions: list[str]


_EMP_ID_RE = re.compile(r"\b(E1\d\d)\b", re.I)
_NAME_TO_ID = {
    "aarav": "E101",
    "priya": "E102",
    "kabir": "E103",
    "ananya": "E104",
    "vikram": "E105",
    "rohan": "E106",
    "neha": "E107",
    "alok": "E108",
    "siddharth": "E109",
    "meera": "E110",
    "arjun": "E111",
    "divya": "E112",
    "karthik": "E113",
    "sneha": "E114",
    "rajat": "E115",
}
_CREATE_TICKET_RE = re.compile(r"\b(create|open|raise|log|submit|file|bana\s*do|banao)\b.{0,35}\bticket\b", re.I)
_APPLY_LEAVE_RE = re.compile(r"\b(apply|book|request|take|submit|laga\s*do|chahiye)\b.{0,28}\b(annual|sick|casual|pto|leave|chhutti|chutti|vacation|day off)\b", re.I)
_SOFTWARE_REQ_RE = re.compile(
    r"\b(request|provision|need|install|get|enable|chahiye)\b.{0,30}\b(docker|figma|aws|copilot|github\s+copilot|jetbrains|slack|notion|jira|license|access)\b",
    re.I,
)
_ASSET_RE = re.compile(r"(?:\b(laptop|macbook|thinkpad|monitor|hardware|asset|assets|device|serial|portatil|portátil|ordinateur|materiel|matériel|geraet|gerät)\b|लैपटॉप|उपकरण)", re.I)
_TICKET_LIST_RE = re.compile(r"\b(my tickets|open tickets|status of.*ticket|list.*tickets|tickets for|show.*tickets|mere tickets|mis tickets|mes tickets|meine tickets)\b", re.I)
_LEAVE_BALANCE_RE = re.compile(r"(?:\b(leave|leaves|chhutti\w*|chutti\w*|pto|sick|casual|annual|vacation|vacaciones|conges|congés|urlaub|urlaubstage|days\s+left|balance|remaining|bachi|bache|kitni|kitne|manager|department)\b|छुट्टी|छुट्टियां|छुट्टियाँ|अवकाश|शेष|बैलेंस)", re.I)
_SELF_REF_RE = re.compile(r"(?:\b(my|i\s+have|me|mine|i\s+need|i\s+want|meri|mera|mere|mujh\w*|apni|apna|mi|mis|yo|mon|ma|mes|je|mein|meine|ich|mir|mich)\b|मेरा|मेरी|मेरे|मुझे)", re.I)


def _to_spoken_text(markdown_text: str) -> str:
    """Convert markdown response to clean natural speech for TTS (strips citations, code ticks, and markdown)."""
    txt = re.sub(r"\*\*(.*?)\*\*", r"\1", markdown_text)
    txt = re.sub(r"`([^`]+)`", r"\1", txt)
    txt = re.sub(r"\*(Source:.*?)\*", "", txt)
    txt = re.sub(r"\[[^\]]+\]", "", txt)
    txt = re.sub(r"^[\-\*>\s#]+", "", txt, flags=re.M)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:480]


def _extract_target_employee_id(query: str, active_employee_id: str | None) -> tuple[str | None, bool]:
    """Return (employee_id, explicitly_targeted_someone)."""
    m = _EMP_ID_RE.search(query)
    if m:
        return m.group(1).upper(), True
    low = query.lower()
    for first_name, eid in _NAME_TO_ID.items():
        if re.search(rf"\b{first_name}\b", low):
            return eid, True
    if active_employee_id and _SELF_REF_RE.search(query):
        return active_employee_id.upper(), False
    return None, False


def _resolve_followup_query(query: str, history: list[dict[str, str]]) -> str:
    """Resolve pronouns like 'raise a ticket for that' using recent conversation history."""
    if not history or not FOLLOWUP_KEYWORDS.search(query):
        return query
    last_user = next((h.get("content", "") for h in reversed(history) if h.get("role") == "user" and h.get("content")), "")
    if not last_user:
        return query
    return f"{query} (Context from previous message: {last_user[:200]})"


def _build_suggestions(route: str, blocked: bool, mcp_calls: list[dict[str, Any]], query: str) -> list[str]:
    if blocked:
        return ["Check my leave balance", "What should I expect in my first week in Bangalore?", "Show 2026 public holidays"]
    if route == "greeting":
        return ["Bhai meri kitni leaves bachi hain?", "What about my laptop and wifi?", "What should I expect in my first week in Bangalore?"]
    tools = {c.get("tool") for c in mcp_calls}
    if "get_employee_leave_balance" in tools:
        return ["Apply 2 days annual leave starting 2027-01-12", "How many public holidays do we get?", "Raise a ticket for leave adjustment"]
    if "get_employee_it_assets" in tools:
        return ["Raise an IT ticket for that", "Request GitHub Copilot access", "My WireGuard VPN keeps disconnecting"]
    if "create_ticket" in tools or "request_software_access" in tools:
        return ["Show my open tickets", "What is the IT support SLA?", "Check my leave balance"]
    if "apply_leave" in tools:
        return ["Check my updated leave balance", "Show 2026 public holidays"]
    if re.search(r"\bvpn|wifi|wi-fi|laptop|password\b", query, re.I):
        return ["Raise a high priority IT ticket for that", "What IT assets are assigned to me?"]
    return ["How many leaves do I have left?", "What about my laptop and wifi?", "Request Docker Desktop access"]


class HelpdeskAgent:
    """Compiled LangGraph agent wrapping Guardrails + RBAC + Compound RAG/MCP + Streaming Synthesis."""

    def __init__(self, settings: Settings | None = None, ephemeral_rag: bool = False) -> None:
        self.settings = settings or get_settings()
        self.rag = PolicyVectorStore(
            docs_dir=self.settings.docs_dir,
            persist_dir=None if ephemeral_rag else self.settings.chroma_persist_dir,
            ephemeral=ephemeral_rag,
        )
        # Re-hydrate any persisted custom KB docs from Postgres/SQLite
        if not ephemeral_rag:
            self.sync_custom_kb_from_db()
        self.graph = self._build_graph()

    def sync_custom_kb_from_db(self) -> None:
        for row in list_custom_kb_docs():
            if row["filename"] not in self.rag.raw_docs:
                self.rag.add_document(title=row["title"], content=row["content"], filename=row["filename"], custom=True)

    def _build_graph(self):
        builder = StateGraph(AgentState)
        builder.add_node("input_guardrail", self._node_input_guardrail)
        builder.add_node("router", self._node_router)
        builder.add_node("greeting", self._node_greeting)
        builder.add_node("rag_retriever", self._node_rag_retriever)
        builder.add_node("mcp_tool_node", self._node_mcp_tools)
        builder.add_node("synthesizer", self._node_synthesizer)
        builder.add_node("output_guardrail", self._node_output_guardrail)

        builder.add_edge(START, "input_guardrail")
        builder.add_conditional_edges(
            "input_guardrail",
            lambda s: "output_guardrail" if s.get("blocked") else "router",
            {"output_guardrail": "output_guardrail", "router": "router"},
        )
        builder.add_conditional_edges(
            "router",
            lambda s: "output_guardrail" if s.get("blocked") else s.get("route", "policy_rag"),
            {
                "output_guardrail": "output_guardrail",
                "greeting": "greeting",
                "policy_rag": "rag_retriever",
                "mcp_only": "mcp_tool_node",
                "hybrid": "mcp_tool_node",
            },
        )
        builder.add_edge("greeting", "output_guardrail")
        builder.add_conditional_edges(
            "mcp_tool_node",
            lambda s: "output_guardrail" if (s.get("blocked") or s.get("route") == "hitl:pending_approval") else ("rag_retriever" if s.get("route") == "hybrid" else "synthesizer"),
            {"output_guardrail": "output_guardrail", "rag_retriever": "rag_retriever", "synthesizer": "synthesizer"},
        )
        builder.add_edge("rag_retriever", "synthesizer")
        builder.add_edge("synthesizer", "output_guardrail")
        builder.add_edge("output_guardrail", END)
        return builder.compile()

    def _node_input_guardrail(self, state: AgentState) -> AgentState:
        has_hist = bool(state.get("history"))
        res = check_input_guardrails(state["query"], has_history=has_hist)
        if not res.allowed:
            return {
                "blocked": True,
                "guardrail_category": res.category,
                "guardrail_reason": res.reason,
                "triggered_rules": res.triggered_rules,
                "route": f"blocked:{res.category}",
                "draft_answer": res.safe_response,
                "retrieved_chunks": [],
                "mcp_calls": [],
                "llm_provider": "guardrail",
            }
        return {
            "blocked": False,
            "guardrail_category": "ok",
            "guardrail_reason": "",
            "triggered_rules": [],
            "effective_query": _resolve_followup_query(state["query"], state.get("history") or []),
        }

    def _node_router(self, state: AgentState) -> AgentState:
        q = state.get("effective_query") or state["query"].strip()
        raw_q = state["query"].strip()
        if GREETING_PATTERN.match(raw_q):
            return {"route": "greeting", "employee_id": state.get("active_employee_id")}

        actor_id = state.get("active_employee_id")
        target_emp, explicit_person = _extract_target_employee_id(q, actor_id)

        wants_create_ticket = bool(_CREATE_TICKET_RE.search(q))
        wants_apply_leave = bool(_APPLY_LEAVE_RE.search(q))
        wants_software = bool(_SOFTWARE_REQ_RE.search(q))

        wants_personal_lookup = bool(
            target_emp and (_LEAVE_BALANCE_RE.search(q) or _ASSET_RE.search(q) or _TICKET_LIST_RE.search(q))
        )
        explicit_policy = bool(
            re.search(
                r"\b(policy|policies|carry\s*forward|vpn|mtu|wifi|wi-fi|dns|ipv6|password|mfa|reimburse|stipend|internet|"
                r"hybrid|office\s+days|maternity|paternity|holiday|holidays|payroll|payslip|appraisal|tax|phishing|"
                r"lost\s+laptop|refresh|medical\s+certificate|sla|first\s+week|day\s*1|onboarding|buddy|lunch|cab|overheat\w*|battery)\b",
                q,
                re.I,
            )
        )
        explicit_personal = bool(
            re.search(
                r"\b(do\s+i\s+have|have\s+i\s+used|my\s+leaves?|meri\s+kitni|kitni\s+leaves?|kitni\s+chh?utti|"
                r"my\s+balance|my\s+laptop|mera\s+laptop|my\s+hardware|my\s+assets?|my\s+tickets?|mere\s+tickets?|"
                r"assigned\s+to\s+me|days\s+left|bachi|bache)\b",
                q,
                re.I,
            )
        )
        if explicit_policy and not (explicit_person or explicit_personal or wants_create_ticket or wants_apply_leave or wants_software):
            wants_personal_lookup = False

        wants_mcp = wants_create_ticket or wants_apply_leave or wants_software or wants_personal_lookup
        resolved_emp = target_emp or actor_id

        # STRICT BACKEND RBAC CHECK BEFORE ANY TOOL EXECUTES!
        if wants_mcp and actor_id and resolved_emp:
            rbac_ok, rbac_reason = check_rbac_access(actor_id, resolved_emp, "query")
            if not rbac_ok:
                return {
                    "blocked": True,
                    "guardrail_category": "rbac_violation",
                    "guardrail_reason": rbac_reason,
                    "triggered_rules": ["cross_employee_access_denied"],
                    "route": "blocked:rbac_violation",
                    "employee_id": resolved_emp,
                    "draft_answer": rbac_reason,
                    "retrieved_chunks": [],
                    "mcp_calls": [],
                    "llm_provider": "guardrail",
                }

        # Compound query detection (e.g. "what about my laptop and wifi?" -> BOTH MCP + Policy RAG!)
        if wants_mcp and explicit_policy and not (wants_create_ticket or wants_apply_leave or wants_software):
            route = "hybrid"
        elif wants_mcp:
            route = "mcp_only"
        else:
            route = "policy_rag"
        return {"route": route, "employee_id": resolved_emp}

    def _node_greeting(self, state: AgentState) -> AgentState:
        emp = get_employee_brief(state.get("active_employee_id") or "") if state.get("active_employee_id") else None
        hi_name = f"Hi {emp['full_name'].split()[0]}!" if emp else "Hello!"
        return {
            "draft_answer": (
                f"{hi_name} I'm **Atlas Desk**, your HR & IT Operations assistant. I can help you in English or Hinglish with:\n"
                "- **Company Policies & Handbooks** — leave rules, 12 fixed holidays, Bangalore/Delhi first-week onboarding, Wi-Fi/VPN fixes, and payroll dates\n"
                "- **Your Live HR & IT Records** — check your remaining leaves, assigned hardware, or open tickets (RBAC-protected)\n"
                "- **Instant Actions** — apply for leave, request software access (Docker, Figma, Copilot, AWS), or raise an IT/HR ticket"
            ),
            "retrieved_chunks": [],
            "mcp_calls": [],
            "llm_provider": "router",
        }

    async def _node_mcp_tools(self, state: AgentState) -> AgentState:
        q = state.get("effective_query") or state["query"]
        actor_id = state.get("active_employee_id") or ""
        emp_id = state.get("employee_id") or actor_id or "E102"
        calls: list[dict[str, Any]] = []
        use_stdio = self.settings.use_mcp_stdio

        # Double-check RBAC inside tool node as defense-in-depth
        if actor_id:
            rbac_ok, rbac_reason = check_rbac_access(actor_id, emp_id, "mcp_tool")
            if not rbac_ok:
                return {
                    "blocked": True,
                    "guardrail_category": "rbac_violation",
                    "guardrail_reason": rbac_reason,
                    "triggered_rules": ["cross_employee_access_denied"],
                    "route": "blocked:rbac_violation",
                    "draft_answer": rbac_reason,
                    "mcp_calls": [],
                    "llm_provider": "guardrail",
                }

        def _policy_denied(tname: str) -> AgentState:
            msg = (
                f"Action blocked by Enterprise Tool Governance Policy: `{tname}` is currently set to **DENY** by your IT/HR Administrator. "
                "Contact Security & Operations if you require temporary policy elevation."
            )
            return {
                "blocked": True,
                "guardrail_category": "policy_denied",
                "guardrail_reason": f"MCP tool '{tname}' is set to DENY in Tool Governance Matrix.",
                "triggered_rules": [f"tool_policy_denied:{tname}"],
                "route": "blocked:policy_denied",
                "draft_answer": msg,
                "mcp_calls": [],
                "llm_provider": "guardrail",
            }

        def _policy_hitl_pause(tname: str, args: dict[str, Any], summary: str) -> AgentState:
            queued = create_pending_mcp_action(emp_id, tname, args, summary)
            dispatch_notification(
                recipient_email="approvals@atlasdesk.io",
                subject=f"[HITL Approval Required] {tname} ({queued['action_id']}) for {queued['employee_name']}",
                body_text=f"Paused by Zero-Trust MCP Governance (ASK_APPROVAL): {summary}",
                channel="email",
            )
            msg = (
                f"**Paused for Human-in-the-Loop Approval (`{queued['action_id']}`)**\n\n"
                f"Per Zero-Trust MCP Governance (`{tname}` = **ASK_APPROVAL**), this action has been queued for **{queued['approver']}** instead of executing automatically:\n"
                f"- **Summary:** {queued['summary']}\n"
                f"- **Next Step:** A Manager or Admin can review and click **Approve & Execute** in **Security & Audit → Pending AI Approvals**."
            )
            return {
                "blocked": False,
                "guardrail_category": "hitl_pending",
                "guardrail_reason": f"Paused by ASK_APPROVAL policy for {tname} ({queued['action_id']}).",
                "triggered_rules": [f"hitl_queued:{tname}"],
                "route": "hitl:pending_approval",
                "draft_answer": msg,
                "mcp_calls": [{"tool": tname, "arguments": args, "result": queued}],
                "llm_provider": "hitl-governance",
            }

        actor_brief = get_employee_brief(actor_id) if actor_id else None
        actor_is_privileged = bool(actor_brief and actor_brief.get("access_role") in {"Manager", "HR Admin", "IT Admin"})

        if _APPLY_LEAVE_RE.search(q):
            pol = get_tool_policy("apply_leave")
            if pol == "DENY":
                return _policy_denied("apply_leave")
            ltype = "Sick" if re.search(r"\bsick\b", q, re.I) else ("Casual" if re.search(r"\bcasual\b", q, re.I) else "Annual")
            dm = re.search(r"\b(\d{1,2})\s*days?\b", q, re.I)
            days = int(dm.group(1)) if dm else 1
            date_m = re.search(r"\b(202\d-\d{2}-\d{2})\b", q)
            start_date = date_m.group(1) if date_m else "2027-01-12"
            reason = re.sub(r"^.*?\b(?:for|because|due to)\b\s*", "", q, flags=re.I).strip()
            if len(reason) < 4 or reason.lower() == q.lower():
                reason = f"{ltype} leave requested via Atlas Assistant"
            args = {"employee_id": emp_id, "leave_type": ltype, "days": days, "start_date": start_date, "reason": reason[:200], "actor_id": actor_id}
            if pol == "ASK_APPROVAL" and actor_id and not actor_is_privileged:
                return _policy_hitl_pause("apply_leave", args, f"Apply {days}d {ltype} leave starting {start_date} — {reason[:120]}")
            res = await call_mcp_tool("apply_leave", args, use_stdio=use_stdio)
            calls.append({"tool": "apply_leave", "arguments": args, "result": res})
        elif _CREATE_TICKET_RE.search(q):
            pol = get_tool_policy("create_ticket")
            if pol == "DENY":
                return _policy_denied("create_ticket")
            cat = "HR" if re.search(r"\b(hr|leave|payroll|reimburse|salary|benefits?)\b", q, re.I) and not re.search(r"\b(vpn|wifi|wi-fi|laptop|password|mfa|it|macbook|software|docker)\b", q, re.I) else "IT"
            prio = "Medium"
            if re.search(r"\b(urgent|critical|emergency|stolen|breach)\b", q, re.I):
                prio = "Urgent"
            elif re.search(r"\b(high)\b", q, re.I):
                prio = "High"
            elif re.search(r"\b(low)\b", q, re.I):
                prio = "Low"
            summary = re.sub(r"^.*?\bticket\b(?:\s+for\s+E\d{3})?[\s:\-]*", "", q, flags=re.I).strip() or q
            args = {"employee_id": emp_id, "category": cat, "summary": summary, "priority": prio, "actor_id": actor_id}
            if pol == "ASK_APPROVAL" and actor_id and not actor_is_privileged:
                return _policy_hitl_pause("create_ticket", args, f"Open {prio} {cat} ticket: {summary[:120]}")
            res = await call_mcp_tool("create_ticket", args, use_stdio=use_stdio)
            calls.append({"tool": "create_ticket", "arguments": args, "result": res})
        elif _SOFTWARE_REQ_RE.search(q):
            pol = get_tool_policy("request_software_access")
            if pol == "DENY":
                return _policy_denied("request_software_access")
            sw_match = re.search(r"\b(Docker\s*Desktop|Docker|GitHub\s*Copilot|Copilot|Figma|AWS\s*Read-Only|AWS|JetBrains|Slack|Notion|Jira)\b", q, re.I)
            sw_name = sw_match.group(1) if sw_match else "Corporate Software License"
            args = {"employee_id": emp_id, "software_name": sw_name, "justification": q[:200], "actor_id": actor_id}
            if pol == "ASK_APPROVAL" and actor_id and not actor_is_privileged:
                return _policy_hitl_pause("request_software_access", args, f"Provision {sw_name} license for {emp_id}")
            res = await call_mcp_tool("request_software_access", args, use_stdio=use_stdio)
            calls.append({"tool": "request_software_access", "arguments": args, "result": res})
        else:
            if _ASSET_RE.search(q):
                if get_tool_policy("get_employee_it_assets") == "DENY":
                    return _policy_denied("get_employee_it_assets")
                args = {"employee_id": emp_id, "actor_id": actor_id}
                res = await call_mcp_tool("get_employee_it_assets", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_it_assets", "arguments": args, "result": res})
            if _TICKET_LIST_RE.search(q):
                if get_tool_policy("get_employee_tickets") == "DENY":
                    return _policy_denied("get_employee_tickets")
                args = {"employee_id": emp_id, "actor_id": actor_id}
                res = await call_mcp_tool("get_employee_tickets", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_tickets", "arguments": args, "result": res})
            if _LEAVE_BALANCE_RE.search(q) or not calls:
                if get_tool_policy("get_employee_leave_balance") == "DENY":
                    return _policy_denied("get_employee_leave_balance")
                args = {"employee_id": emp_id, "actor_id": actor_id}
                res = await call_mcp_tool("get_employee_leave_balance", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_leave_balance", "arguments": args, "result": res})

        return {"mcp_calls": calls}

    def _node_rag_retriever(self, state: AgentState) -> AgentState:
        q = state.get("effective_query") or state["query"]
        chunks: list[PolicyChunk] = self.rag.search(q, top_k=4, min_score=0.27)
        if not chunks and state.get("route") == "policy_rag":
            record_knowledge_gap(
                state.get("query") or q,
                employee_id=state.get("active_employee_id") or "E102",
                language=state.get("language") or "en",
            )
        serialized = [
            {
                "source": c.source,
                "section": c.section,
                "citation": c.citation,
                "score": c.score,
                "content": c.content,
                "excerpt": " ".join(c.content.splitlines()[1:4]).strip()[:260],
            }
            for c in chunks
        ]
        return {"retrieved_chunks": serialized}

    def _node_synthesizer(self, state: AgentState) -> AgentState:
        chunks = state.get("retrieved_chunks") or []
        mcp_calls = state.get("mcp_calls") or []
        context_blocks = [f"{c['citation']}\n{c['content']}" for c in chunks]
        active_emp = get_employee_brief(state.get("active_employee_id") or "") if state.get("active_employee_id") else None
        answer, provider = synthesize_answer(
            query=state.get("effective_query") or state["query"],
            context_blocks=context_blocks,
            mcp_results=mcp_calls,
            settings=self.settings,
            history=state.get("history"),
            active_employee=active_emp,
            llm_override=state.get("llm_override"),
            language=state.get("language") or "en",
        )
        return {"draft_answer": answer, "llm_provider": provider}

    def _node_output_guardrail(self, state: AgentState) -> AgentState:
        sanitized, redactions = redact_pii(state.get("draft_answer", ""))
        suggestions = _build_suggestions(
            state.get("route", ""),
            bool(state.get("blocked", False)),
            state.get("mcp_calls") or [],
            state.get("query", ""),
        )
        return {
            "answer": sanitized,
            "spoken_text": _to_spoken_text(sanitized),
            "redactions": redactions,
            "suggested_actions": suggestions,
        }

    async def ask(
        self,
        query: str,
        channel: str = "text",
        active_employee_id: str | None = None,
        history: list[dict[str, str]] | None = None,
        llm_override: dict[str, str] | None = None,
        language: str = "en",
    ) -> dict[str, Any]:
        final: AgentState = await self.graph.ainvoke(
            {
                "query": query,
                "channel": channel,
                "language": language or "en",
                "active_employee_id": active_employee_id,
                "history": history or [],
                "llm_override": llm_override,
            }
        )
        ans_text = final.get("answer", "")
        ctx_chars = sum(len(c.get("content", "")) for c in (final.get("retrieved_chunks") or []))
        prompt_tokens = max(12, (len(query) + ctx_chars) // 4)
        completion_tokens = max(8, len(ans_text) // 4)
        # Gemini Flash Lite blended rate (~₹0.000018/in-tok + ₹0.00007/out-tok); 0 for local/guardrail
        is_cloud = str(final.get("llm_provider", "")).startswith(("gemini:", "groq:", "openai:", "anthropic:"))
        cost_inr = round((prompt_tokens * 0.000018 + completion_tokens * 0.00007), 4) if is_cloud else 0.0
        return {
            "query": query,
            "channel": channel,
            "answer": ans_text,
            "spoken_text": final.get("spoken_text", ""),
            "blocked": bool(final.get("blocked", False)),
            "guardrails": {
                "input_category": final.get("guardrail_category", "ok"),
                "reason": final.get("guardrail_reason", ""),
                "triggered_rules": final.get("triggered_rules", []),
                "pii_redactions": final.get("redactions", []),
            },
            "route": final.get("route", ""),
            "sources": [
                {
                    "citation": c["citation"],
                    "source": c["source"],
                    "section": c["section"],
                    "score": c["score"],
                    "excerpt": c.get("excerpt", ""),
                }
                for c in (final.get("retrieved_chunks") or [])
            ],
            "mcp_calls": final.get("mcp_calls") or [],
            "llm_provider": final.get("llm_provider", "grounded-local"),
            "suggested_actions": final.get("suggested_actions") or [],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost_inr": cost_inr,
                "cache_hit": bool(self.rag.last_cache_hit),
            },
        }

    async def prepare_context(
        self,
        query: str,
        channel: str = "text",
        active_employee_id: str | None = None,
        history: list[dict[str, str]] | None = None,
        llm_override: dict[str, str] | None = None,
        language: str = "en",
    ) -> AgentState:
        """Execute Guardrails + RBAC + Router + RAG + MCP before streaming synthesis tokens."""
        state: AgentState = {
            "query": query,
            "channel": channel,
            "language": language or "en",
            "active_employee_id": active_employee_id,
            "history": history or [],
            "llm_override": llm_override,
        }
        state.update(self._node_input_guardrail(state))
        if state.get("blocked"):
            state.update(self._node_output_guardrail(state))
            return state
        state.update(self._node_router(state))
        if state.get("blocked"):
            state.update(self._node_output_guardrail(state))
            return state
        if state.get("route") == "greeting":
            state.update(self._node_greeting(state))
            state.update(self._node_output_guardrail(state))
            return state
        if state.get("route") in {"mcp_only", "hybrid"}:
            state.update(await self._node_mcp_tools(state))
            if state.get("blocked") or state.get("route") == "hitl:pending_approval":
                state.update(self._node_output_guardrail(state))
                return state
        if state.get("route") in {"policy_rag", "hybrid"}:
            state.update(self._node_rag_retriever(state))
        return state

    def stream_tokens_for_state(self, state: AgentState) -> tuple[Iterator[str], str]:
        """Return (token_iterator, provider_label) for SSE streaming."""
        chunks = state.get("retrieved_chunks") or []
        mcp_calls = state.get("mcp_calls") or []
        context_blocks = [f"{c['citation']}\n{c['content']}" for c in chunks]
        active_emp = get_employee_brief(state.get("active_employee_id") or "") if state.get("active_employee_id") else None
        provider, api_key, model = _resolve_provider(self.settings, state.get("llm_override"))

        if provider == "gemini" and api_key:
            prompt = _build_user_prompt(
                state.get("effective_query") or state["query"],
                context_blocks,
                mcp_calls,
                active_emp,
                language=state.get("language") or "en",
            )
            return stream_gemini_tokens(api_key, model, prompt, state.get("history")), f"gemini:{model}"

        # Non-Gemini providers or offline fallback: synthesize then yield smooth token chunks
        ans, prov = synthesize_answer(
            query=state.get("effective_query") or state["query"],
            context_blocks=context_blocks,
            mcp_results=mcp_calls,
            settings=self.settings,
            history=state.get("history"),
            active_employee=active_emp,
            llm_override=state.get("llm_override"),
            language=state.get("language") or "en",
        )

        def _chunked() -> Iterator[str]:
            words = ans.split(" ")
            for i in range(0, len(words), 4):
                piece = " ".join(words[i : i + 4])
                yield piece + (" " if i + 4 < len(words) else "")

        return _chunked(), prov
