"""Pluggable LLM synthesis layer (OpenAI / Anthropic / Gemini / Groq + deterministic grounded fallback)."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from app.config import Settings

SYSTEM_PROMPT = (
    "You are an internal HR & IT Helpdesk AI Agent. Answer strictly using ONLY the provided "
    "policy excerpts and MCP tool outputs. Always cite policy sources inline as [filename § Section]. "
    "Never invent policy rules or employee data. If the context does not contain the answer, say so clearly. "
    "Never expose personal email addresses, phone numbers, PAN/SSN/Aadhaar, or salary figures."
)


def synthesize_answer(
    query: str,
    context_blocks: list[str],
    mcp_results: list[dict[str, Any]],
    settings: Settings,
) -> tuple[str, str]:
    """Return (answer_text, provider_used)."""
    prompt = _build_user_prompt(query, context_blocks, mcp_results)
    provider = _resolve_provider(settings)

    try:
        if provider == "openai":
            return _call_openai_compat(
                url="https://api.openai.com/v1/chat/completions",
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                prompt=prompt,
            ), f"openai:{settings.openai_model}"
        if provider == "groq":
            return _call_openai_compat(
                url="https://api.groq.com/openai/v1/chat/completions",
                api_key=settings.groq_api_key,
                model=settings.groq_model,
                prompt=prompt,
            ), f"groq:{settings.groq_model}"
        if provider == "anthropic":
            return _call_anthropic(settings.anthropic_api_key, settings.anthropic_model, prompt), f"anthropic:{settings.anthropic_model}"
        if provider == "gemini":
            return _call_gemini(settings.gemini_api_key, settings.gemini_model, prompt), f"gemini:{settings.gemini_model}"
    except Exception:
        pass

    return _deterministic_synthesize(query, context_blocks, mcp_results), "grounded-local"


def _resolve_provider(settings: Settings) -> str:
    if settings.llm_provider in {"openai", "anthropic", "gemini", "groq", "local"}:
        return settings.llm_provider
    if settings.anthropic_api_key:
        return "anthropic"
    if settings.openai_api_key:
        return "openai"
    if settings.gemini_api_key:
        return "gemini"
    if settings.groq_api_key:
        return "groq"
    return "local"


def _build_user_prompt(query: str, context_blocks: list[str], mcp_results: list[dict[str, Any]]) -> str:
    parts = [f"Employee Question: {query}"]
    if mcp_results:
        parts.append("MCP Database Tool Results:\n" + json.dumps(mcp_results, indent=2))
    if context_blocks:
        parts.append("Retrieved HR/IT Policy Excerpts:\n" + "\n\n---\n\n".join(context_blocks))
    parts.append("Provide a concise, accurate answer citing sources inline.")
    return "\n\n".join(parts)


def _call_openai_compat(url: str, api_key: str, model: str, prompt: str) -> str:
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def _call_anthropic(api_key: str, model: str, prompt: str) -> str:
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 512,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["content"][0]["text"].strip()


def _call_gemini(api_key: str, model: str, prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    body = json.dumps(
        {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1},
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()


def _deterministic_synthesize(query: str, context_blocks: list[str], mcp_results: list[dict[str, Any]]) -> str:
    """Grounded offline synthesizer that formats MCP results & RAG excerpts with exact citations."""
    sections: list[str] = []

    for call in mcp_results:
        tool = call.get("tool", "")
        res = call.get("result", {})
        if tool == "get_employee_leave_balance":
            if not res.get("found"):
                sections.append(f"I could not find an employee record for {res.get('employee_id', 'that ID')}.")
            else:
                sections.append(
                    f"**{res['full_name']} ({res['employee_id']})** — {res['role_title']}, {res['department']} ({res['office_location']} office, Manager: {res['manager_name']}):\n"
                    f"- **Annual Leave remaining:** {res['annual_leave_remaining']} days (used {res['annual_leave_used']} of {res['annual_leave_total']})\n"
                    f"- **Sick Leave remaining:** {res['sick_leave_remaining']} days (of {res['sick_leave_total']})\n"
                    f"- **Casual Leave remaining:** {res['casual_leave_remaining']} days (of {res['casual_leave_total']})\n"
                    f"*(Source: Postgres MCP · `get_employee_leave_balance`)*"
                )
        elif tool == "get_employee_it_assets":
            if not res.get("found"):
                sections.append(f"I could not find IT asset records for {res.get('employee_id', 'that ID')}.")
            else:
                emp = res["employee"]
                assets = res.get("assets", [])
                if not assets:
                    sections.append(f"No IT assets are currently assigned to {emp['full_name']} ({emp['employee_id']}).")
                else:
                    lines = [f"**Assigned IT Assets for {emp['full_name']} ({emp['employee_id']}):**"]
                    for a in assets:
                        lines.append(f"- {a['device_type']}: **{a['model_name']}** (Asset `{a['asset_id']}`, Serial `{a['serial_number']}`, Status: {a['status']})")
                    lines.append("*(Source: Postgres MCP · `get_employee_it_assets`)*")
                    sections.append("\n".join(lines))
        elif tool == "get_employee_tickets":
            tickets = res.get("tickets", [])
            if not tickets:
                sections.append(f"No helpdesk tickets found for {res.get('employee_id')}.")
            else:
                lines = [f"**Helpdesk Tickets for {res.get('employee_id')}:**"]
                for t in tickets:
                    lines.append(f"- `{t['ticket_id']}` [{t['category']} · {t['priority']} · {t['status']}]: {t['summary']}")
                lines.append("*(Source: Postgres MCP · `get_employee_tickets`)*")
                sections.append("\n".join(lines))
        elif tool == "create_ticket":
            if res.get("created"):
                sections.append(
                    f"Created **{res['category']} ticket `{res['ticket_id']}`** ({res['priority']} priority, Status: `{res['status']}`) "
                    f"for **{res['employee_name']} ({res['employee_id']})**:\n"
                    f"> {res['summary']}\n"
                    f"*(Source: Postgres MCP · `create_ticket`)*"
                )
            else:
                sections.append(f"Could not create ticket: {res.get('error', 'unknown error')}")

    if context_blocks:
        top_blocks = context_blocks[:2]
        policy_lines = ["**Based on company HR/IT policy:**"]
        for blk in top_blocks:
            policy_lines.append(blk)
        sections.append("\n\n".join(policy_lines))

    if not sections:
        return (
            "I don't have information on that in our HR/IT policy documents or employee records. "
            "Please contact HR (People Operations) or raise an IT helpdesk ticket for further assistance."
        )

    return "\n\n".join(sections)
