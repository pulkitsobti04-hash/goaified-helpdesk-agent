"""LangGraph HR/IT Helpdesk AI Agent with RAG, Postgres MCP tools, and Input/Output Guardrails."""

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


_EMP_ID_RE = re.compile(r"\b(E\d{3})\b", re.I)
_CREATE_TICKET_RE = re.compile(r"\b(create|open|raise|log|submit|file)\b.{0,30}\bticket\b", re.I)
_ASSET_RE = re.compile(r"\b(laptop|macbook|thinkpad|monitor|hardware|asset|assets|device|serial)\b", re.I)
_TICKET_LIST_RE = re.compile(r"\b(my tickets|open tickets|status of.*ticket|list.*tickets|tickets for)\b", re.I)
_LEAVE_BALANCE_RE = re.compile(r"\b(leave|leaves|pto|sick|casual|annual|vacation|days\s+left|balance|remaining|manager|department)\b", re.I)


def _to_spoken_text(markdown_text: str) -> str:
    """Convert markdown response to clean natural speech for TTS."""
    txt = re.sub(r"\*\*(.*?)\*\*", r"\1", markdown_text)
    txt = re.sub(r"`([^`]+)`", r"\1", txt)
    txt = re.sub(r"\*\((.*?)\)\*", "", txt)
    txt = re.sub(r"\[([^\]]+\.md[^\]]*)\]", "", txt)
    txt = re.sub(r"^[\-\*>\s#]+", "", txt, flags=re.M)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


class HelpdeskAgent:
    """Compiled LangGraph agent wrapping Guardrails + ChromaDB RAG + Postgres MCP + Synthesis."""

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
            return {"route": "greeting", "employee_id": None}

        emp_match = _EMP_ID_RE.search(q)
        emp_id = emp_match.group(1).upper() if emp_match else None

        wants_create_ticket = bool(_CREATE_TICKET_RE.search(q))
        wants_mcp = bool(emp_id) or wants_create_ticket
        wants_policy = bool(
            re.search(r"\b(policy|policies|carry\s*forward|vpn|mtu|password|mfa|reimburse|stipend|internet|hybrid|office\s+days|maternity|paternity|holiday|phishing|lost\s+laptop|refresh|medical\s+certificate)\b", q, re.I)
        )

        if wants_mcp and wants_policy and not wants_create_ticket:
            route = "hybrid"
        elif wants_mcp:
            route = "mcp_only"
        else:
            route = "policy_rag"
        return {"route": route, "employee_id": emp_id}

    def _node_greeting(self, state: AgentState) -> AgentState:
        return {
            "draft_answer": (
                "Hello! I'm your HR & IT Helpdesk AI Agent. I can help you with:\n"
                "- **HR & IT Policies** (leave carry-forward, WFH/hybrid schedule, reimbursements, VPN/MFA security) with citations\n"
                "- **Employee Lookups via Postgres MCP** (e.g., *'How many leave days does E102 have left?'* or *'What assets are assigned to E104?'*)\n"
                "- **Creating Support Tickets** (e.g., *'Create a high-priority IT ticket for E102: VPN disconnecting on macOS'*)"
            ),
            "retrieved_chunks": [],
            "mcp_calls": [],
            "llm_provider": "router",
        }

    async def _node_mcp_tools(self, state: AgentState) -> AgentState:
        q = state["query"]
        emp_id = state.get("employee_id") or "E102"
        calls: list[dict[str, Any]] = []
        use_stdio = self.settings.use_mcp_stdio

        if _CREATE_TICKET_RE.search(q):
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
        chunks: list[PolicyChunk] = self.rag.search(state["query"], top_k=3, min_score=0.26)
        serialized = [
            {
                "source": c.source,
                "section": c.section,
                "citation": c.citation,
                "score": c.score,
                "content": c.content,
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
        )
        return {"draft_answer": answer, "llm_provider": provider}

    def _node_output_guardrail(self, state: AgentState) -> AgentState:
        sanitized, redactions = redact_pii(state.get("draft_answer", ""))
        return {
            "answer": sanitized,
            "spoken_text": _to_spoken_text(sanitized),
            "redactions": redactions,
        }

    async def ask(self, query: str, channel: str = "text") -> dict[str, Any]:
        final: AgentState = await self.graph.ainvoke({"query": query, "channel": channel})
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
                {"citation": c["citation"], "source": c["source"], "section": c["section"], "score": c["score"]}
                for c in (final.get("retrieved_chunks") or [])
            ],
            "mcp_calls": final.get("mcp_calls") or [],
            "llm_provider": final.get("llm_provider", "grounded-local"),
        }
