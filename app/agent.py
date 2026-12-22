"""LangGraph HR/IT Helpdesk AI Agent with RAG, Postgres MCP tools, Multi-Turn Persona Context, and Guardrails."""

from __future__ import annotations

import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.config import Settings, get_settings
from app.guardrails import GREETING_PATTERN, check_input_guardrails, redact_pii
from app.llm import synthesize_answer
from app.mcp_client import call_mcp_tool
from app.rag import PolicyChunk, PolicyVectorStore


class AgentState(TypedDict, total=False):
    query: str
    channel: str  # "text" | "voice"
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


_EMP_ID_RE = re.compile(r"\b(E\d{3})\b", re.I)
_NAME_TO_ID = {
    "aarav": "E101",
    "priya": "E102",
    "kabir": "E103",
    "ananya": "E104",
    "vikram": "E105",
}
_CREATE_TICKET_RE = re.compile(r"\b(create|open|raise|log|submit|file)\b.{0,35}\bticket\b", re.I)
_APPLY_LEAVE_RE = re.compile(r"\b(apply|book|request|take|submit)\b.{0,28}\b(annual|sick|casual|pto|leave|vacation|day off)\b", re.I)
_SOFTWARE_REQ_RE = re.compile(
    r"\b(request|provision|need|install|get|enable)\b.{0,30}\b(docker|figma|aws|copilot|github\s+copilot|jetbrains|slack|notion|jira|license|access)\b",
    re.I,
)
_ASSET_RE = re.compile(r"\b(laptop|macbook|thinkpad|monitor|hardware|asset|assets|device|serial)\b", re.I)
_TICKET_LIST_RE = re.compile(r"\b(my tickets|open tickets|status of.*ticket|list.*tickets|tickets for|show.*tickets)\b", re.I)
_LEAVE_BALANCE_RE = re.compile(r"\b(leave|leaves|pto|sick|casual|annual|vacation|days\s+left|balance|remaining|manager|department)\b", re.I)
_SELF_REF_RE = re.compile(r"\b(my|i\s+have|me|mine|i\s+need|i\s+want)\b", re.I)


def _to_spoken_text(markdown_text: str) -> str:
    """Convert markdown response to clean natural speech for TTS."""
    txt = re.sub(r"\*\*(.*?)\*\*", r"\1", markdown_text)
    txt = re.sub(r"`([^`]+)`", r"\1", txt)
    txt = re.sub(r"\*(Source:.*?)\*", "", txt)
    txt = re.sub(r"\[([^\]]+\.md[^\]]*)\]", "", txt)
    txt = re.sub(r"^[\-\*>\s#]+", "", txt, flags=re.M)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _extract_employee_id(query: str, active_employee_id: str | None) -> str | None:
    m = _EMP_ID_RE.search(query)
    if m:
        return m.group(1).upper()
    low = query.lower()
    for first_name, eid in _NAME_TO_ID.items():
        if re.search(rf"\b{first_name}\b", low):
            return eid
    if active_employee_id and _SELF_REF_RE.search(query):
        return active_employee_id.upper()
    return None


def _build_suggestions(route: str, blocked: bool, mcp_calls: list[dict[str, Any]], query: str) -> list[str]:
    if blocked:
        return ["Check my leave balance", "Annual leave carry-forward policy", "View 2026 holiday calendar"]
    if route == "greeting":
        return ["How many leaves do I have left?", "What IT assets are assigned to me?", "Show 2026 public holidays"]
    tools = {c.get("tool") for c in mcp_calls}
    if "get_employee_leave_balance" in tools:
        return ["Apply 2 days annual leave starting 2027-01-12", "Annual leave carry-forward rules", "Show 2026 public holidays"]
    if "get_employee_it_assets" in tools:
        return ["Request GitHub Copilot access", "My WireGuard VPN keeps disconnecting", "Show my open tickets"]
    if "create_ticket" in tools or "request_software_access" in tools:
        return ["Show my open tickets", "What is the software provisioning SLA?", "Check my leave balance"]
    if "apply_leave" in tools:
        return ["Check my updated leave balance", "Show 2026 public holidays"]
    if re.search(r"\bvpn|wifi|laptop|password\b", query, re.I):
        return ["Create a high priority IT ticket for VPN disconnect", "What IT assets are assigned to me?"]
    return ["How many leaves do I have left?", "What is the WFH internet reimbursement cap?", "Request Docker Desktop access"]


class HelpdeskAgent:
    """Compiled LangGraph agent wrapping Guardrails + RAG + Postgres MCP + Synthesis."""

    def __init__(self, settings: Settings | None = None, ephemeral_rag: bool = False) -> None:
        self.settings = settings or get_settings()
        self.rag = PolicyVectorStore(
            docs_dir=self.settings.docs_dir,
            persist_dir=None if ephemeral_rag else self.settings.chroma_persist_dir,
            ephemeral=ephemeral_rag,
        )
        self.graph = self._build_graph()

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
            lambda s: s.get("route", "policy_rag"),
            {
                "greeting": "greeting",
                "policy_rag": "rag_retriever",
                "mcp_only": "mcp_tool_node",
                "hybrid": "mcp_tool_node",
            },
        )
        builder.add_edge("greeting", "output_guardrail")
        builder.add_conditional_edges(
            "mcp_tool_node",
            lambda s: "rag_retriever" if s.get("route") == "hybrid" else "synthesizer",
            {"rag_retriever": "rag_retriever", "synthesizer": "synthesizer"},
        )
        builder.add_edge("rag_retriever", "synthesizer")
        builder.add_edge("synthesizer", "output_guardrail")
        builder.add_edge("output_guardrail", END)
        return builder.compile()

    def _node_input_guardrail(self, state: AgentState) -> AgentState:
        res = check_input_guardrails(state["query"])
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
        }

    def _node_router(self, state: AgentState) -> AgentState:
        q = state["query"].strip()
        if GREETING_PATTERN.match(q):
            return {"route": "greeting", "employee_id": state.get("active_employee_id")}

        emp_id = _extract_employee_id(q, state.get("active_employee_id"))
        wants_create_ticket = bool(_CREATE_TICKET_RE.search(q))
        wants_apply_leave = bool(_APPLY_LEAVE_RE.search(q))
        wants_software = bool(_SOFTWARE_REQ_RE.search(q))
        wants_personal_lookup = bool(
            emp_id and (_LEAVE_BALANCE_RE.search(q) or _ASSET_RE.search(q) or _TICKET_LIST_RE.search(q))
        )
        # Note: distinguish "What is the company policy on lost laptop?" (policy) vs "What laptop is assigned to me / E102?" (MCP)
        explicit_policy = bool(
            re.search(
                r"\b(policy|policies|carry\s*forward|vpn|mtu|password|mfa|reimburse|stipend|internet|hybrid|office\s+days|"
                r"maternity|paternity|holiday|holidays|payroll|payslip|appraisal|tax|phishing|lost\s+laptop|refresh|medical\s+certificate|sla)\b",
                q,
                re.I,
            )
        )
        explicit_personal = bool(
            re.search(r"\b(do\s+i\s+have|have\s+i\s+used|my\s+leaves?|my\s+balance|my\s+laptop|my\s+hardware|my\s+assets?|my\s+tickets?|assigned\s+to\s+me|days\s+left)\b", q, re.I)
        )
        if explicit_policy and not (_EMP_ID_RE.search(q) or explicit_personal or wants_create_ticket or wants_apply_leave or wants_software):
            # e.g., "My WireGuard VPN keeps disconnecting on macOS" -> policy RAG!
            wants_personal_lookup = False

        wants_mcp = wants_create_ticket or wants_apply_leave or wants_software or wants_personal_lookup

        if wants_mcp and explicit_policy and not (wants_create_ticket or wants_apply_leave or wants_software):
            route = "hybrid"
        elif wants_mcp:
            route = "mcp_only"
        else:
            route = "policy_rag"
        return {"route": route, "employee_id": emp_id or state.get("active_employee_id")}

    def _node_greeting(self, state: AgentState) -> AgentState:
        return {
            "draft_answer": (
                "Hi! I'm **Atlas Desk**, your HR & IT Operations assistant. I can help you right away with:\n"
                "- **Company Policies & Handbooks** — leave rules, 2026 holidays, payroll schedule, WFH stipends, and VPN/security steps with verified citations\n"
                "- **Your Live HR & IT Records** — check your remaining leave balance, assigned hardware, or open tickets\n"
                "- **Instant Actions** — apply for leave, request software access (Docker, Figma, Copilot, AWS), or raise an IT/HR ticket"
            ),
            "retrieved_chunks": [],
            "mcp_calls": [],
            "llm_provider": "router",
        }

    async def _node_mcp_tools(self, state: AgentState) -> AgentState:
        q = state["query"]
        emp_id = state.get("employee_id") or state.get("active_employee_id") or "E102"
        calls: list[dict[str, Any]] = []
        use_stdio = self.settings.use_mcp_stdio

        if _APPLY_LEAVE_RE.search(q):
            ltype = "Sick" if re.search(r"\bsick\b", q, re.I) else ("Casual" if re.search(r"\bcasual\b", q, re.I) else "Annual")
            dm = re.search(r"\b(\d{1,2})\s*days?\b", q, re.I)
            days = int(dm.group(1)) if dm else 1
            date_m = re.search(r"\b(202\d-\d{2}-\d{2})\b", q)
            start_date = date_m.group(1) if date_m else "2027-01-12"
            reason = re.sub(r"^.*?\b(?:for|because|due to)\b\s*", "", q, flags=re.I).strip()
            if len(reason) < 4 or reason.lower() == q.lower():
                reason = f"{ltype} leave requested via Atlas Assistant"
            args = {"employee_id": emp_id, "leave_type": ltype, "days": days, "start_date": start_date, "reason": reason[:200]}
            res = await call_mcp_tool("apply_leave", args, use_stdio=use_stdio)
            calls.append({"tool": "apply_leave", "arguments": args, "result": res})
        elif _CREATE_TICKET_RE.search(q):
            cat = "HR" if re.search(r"\b(hr|leave|payroll|reimburse|salary|benefits?)\b", q, re.I) and not re.search(r"\b(vpn|laptop|wifi|password|mfa|it|macbook|software|docker)\b", q, re.I) else "IT"
            prio = "Medium"
            if re.search(r"\b(urgent|critical|emergency|stolen|breach)\b", q, re.I):
                prio = "Urgent"
            elif re.search(r"\b(high)\b", q, re.I):
                prio = "High"
            elif re.search(r"\b(low)\b", q, re.I):
                prio = "Low"
            summary = re.sub(r"^.*?\bticket\b(?:\s+for\s+E\d{3})?[\s:\-]*", "", q, flags=re.I).strip() or q
            args = {"employee_id": emp_id, "category": cat, "summary": summary, "priority": prio}
            res = await call_mcp_tool("create_ticket", args, use_stdio=use_stdio)
            calls.append({"tool": "create_ticket", "arguments": args, "result": res})
        elif _SOFTWARE_REQ_RE.search(q):
            sw_match = re.search(r"\b(Docker\s*Desktop|Docker|GitHub\s*Copilot|Copilot|Figma|AWS\s*Read-Only|AWS|JetBrains|Slack|Notion|Jira)\b", q, re.I)
            sw_name = sw_match.group(1) if sw_match else "Corporate Software License"
            args = {"employee_id": emp_id, "software_name": sw_name, "justification": q[:200]}
            res = await call_mcp_tool("request_software_access", args, use_stdio=use_stdio)
            calls.append({"tool": "request_software_access", "arguments": args, "result": res})
        else:
            if _ASSET_RE.search(q):
                args = {"employee_id": emp_id}
                res = await call_mcp_tool("get_employee_it_assets", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_it_assets", "arguments": args, "result": res})
            if _TICKET_LIST_RE.search(q):
                args = {"employee_id": emp_id}
                res = await call_mcp_tool("get_employee_tickets", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_tickets", "arguments": args, "result": res})
            if _LEAVE_BALANCE_RE.search(q) or not calls:
                args = {"employee_id": emp_id}
                res = await call_mcp_tool("get_employee_leave_balance", args, use_stdio=use_stdio)
                calls.append({"tool": "get_employee_leave_balance", "arguments": args, "result": res})

        return {"mcp_calls": calls}

    def _node_rag_retriever(self, state: AgentState) -> AgentState:
        chunks: list[PolicyChunk] = self.rag.search(state["query"], top_k=3, min_score=0.27)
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
        answer, provider = synthesize_answer(
            query=state["query"],
            context_blocks=context_blocks,
            mcp_results=mcp_calls,
            settings=self.settings,
            history=state.get("history"),
            llm_override=state.get("llm_override"),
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
    ) -> dict[str, Any]:
        final: AgentState = await self.graph.ainvoke(
            {
                "query": query,
                "channel": channel,
                "active_employee_id": active_employee_id,
                "history": history or [],
                "llm_override": llm_override,
            }
        )
        return {
            "query": query,
            "channel": channel,
            "answer": final.get("answer", ""),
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
        }
