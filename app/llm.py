"""Pluggable LLM synthesis layer (Groq / Gemini / OpenAI / Anthropic + intelligent grounded fallback)."""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any

from app.config import Settings

SYSTEM_PROMPT = (
    "You are Atlas Desk, an executive-grade internal HR & IT Operations AI assistant (similar to Moveworks and Glean). "
    "Respond in natural, concise, helpful prose — lead with the direct answer first, then clean bullet points if needed. "
    "Strictly ground every factual claim in the provided policy excerpts and verified MCP database tool results. "
    "Cite policy documents cleanly inline as [filename § Section]. "
    "Never invent policies, leave balances, or ticket numbers. If the context lacks the answer, say so honestly and offer to open a ticket. "
    "Never expose personal email addresses, phone numbers, PAN/SSN/Aadhaar, or salary figures."
)


def synthesize_answer(
    query: str,
    context_blocks: list[str],
    mcp_results: list[dict[str, Any]],
    settings: Settings,
    history: list[dict[str, str]] | None = None,
    active_employee: dict[str, Any] | None = None,
    llm_override: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Return (answer_text, provider_used)."""
    prompt = _build_user_prompt(query, context_blocks, mcp_results, active_employee)
    provider, api_key, model = _resolve_provider(settings, llm_override)

    try:
        if provider == "groq" and api_key:
            return _call_openai_compat(
                url="https://api.groq.com/openai/v1/chat/completions",
                api_key=api_key,
                model=model,
                prompt=prompt,
                history=history,
            ), f"groq:{model}"
        if provider == "openai" and api_key:
            return _call_openai_compat(
                url="https://api.openai.com/v1/chat/completions",
                api_key=api_key,
                model=model,
                prompt=prompt,
                history=history,
            ), f"openai:{model}"
        if provider == "anthropic" and api_key:
            return _call_anthropic(api_key, model, prompt, history), f"anthropic:{model}"
        if provider == "gemini" and api_key:
            return _call_gemini(api_key, model, prompt, history), f"gemini:{model}"
    except Exception:
        pass

    return _deterministic_synthesize(query, context_blocks, mcp_results), "grounded-local"


def _resolve_provider(settings: Settings, override: dict[str, str] | None = None) -> tuple[str, str, str]:
    if override and override.get("api_key"):
        prov = (override.get("provider") or "groq").lower().strip()
        key = override["api_key"].strip()
        default_models = {
            "groq": settings.groq_model,
            "gemini": settings.gemini_model,
            "openai": settings.openai_model,
            "anthropic": settings.anthropic_model,
        }
        return prov, key, (override.get("model") or default_models.get(prov, settings.groq_model)).strip()

    if settings.llm_provider == "local":
        return "local", "", ""
    if settings.llm_provider == "groq" or (settings.llm_provider == "auto" and settings.groq_api_key):
        return "groq", settings.groq_api_key, settings.groq_model
    if settings.llm_provider == "gemini" or (settings.llm_provider == "auto" and settings.gemini_api_key):
        return "gemini", settings.gemini_api_key, settings.gemini_model
    if settings.llm_provider == "openai" or (settings.llm_provider == "auto" and settings.openai_api_key):
        return "openai", settings.openai_api_key, settings.openai_model
    if settings.llm_provider == "anthropic" or (settings.llm_provider == "auto" and settings.anthropic_api_key):
        return "anthropic", settings.anthropic_api_key, settings.anthropic_model
    return "local", "", ""


def _build_user_prompt(
    query: str,
    context_blocks: list[str],
    mcp_results: list[dict[str, Any]],
    active_employee: dict[str, Any] | None = None,
) -> str:
    parts = []
    if active_employee:
        parts.append(
            f"Logged-in Employee Context: {active_employee.get('full_name')} ({active_employee.get('employee_id')}), "
            f"{active_employee.get('role_title')} in {active_employee.get('department')} ({active_employee.get('office_location')} office, Manager: {active_employee.get('manager_name')})."
        )
    parts.append(f"Current Question: {query}")
    if mcp_results:
        parts.append("Verified Live Database Tool Results (MCP):\n" + json.dumps(mcp_results, indent=2))
    if context_blocks:
        parts.append("Retrieved Company Handbook Excerpts:\n" + "\n\n---\n\n".join(context_blocks))
    parts.append("Answer clearly and naturally using only the verified data above, citing policy sections inline where relevant.")
    return "\n\n".join(parts)


def _call_openai_compat(
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    history: list[dict[str, str]] | None = None,
) -> str:
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for h in (history or [])[-6:]:
        role = "assistant" if h.get("role") in {"bot", "assistant"} else "user"
        if h.get("content"):
            messages.append({"role": role, "content": h["content"][:800]})
    messages.append({"role": "user", "content": prompt})

    body = json.dumps({"model": model, "temperature": 0.2, "max_tokens": 600, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "AtlasDesk/2.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def _call_anthropic(
    api_key: str,
    model: str,
    prompt: str,
    history: list[dict[str, str]] | None = None,
) -> str:
    messages = []
    for h in (history or [])[-6:]:
        role = "assistant" if h.get("role") in {"bot", "assistant"} else "user"
        if h.get("content"):
            messages.append({"role": role, "content": h["content"][:800]})
    messages.append({"role": "user", "content": prompt})

    body = json.dumps({"model": model, "max_tokens": 600, "system": SYSTEM_PROMPT, "messages": messages}).encode("utf-8")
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


def _call_gemini(
    api_key: str,
    model: str,
    prompt: str,
    history: list[dict[str, str]] | None = None,
) -> str:
    contents = []
    for h in (history or [])[-6:]:
        role = "model" if h.get("role") in {"bot", "assistant"} else "user"
        if h.get("content"):
            contents.append({"role": role, "parts": [{"text": h["content"][:800]}]})
    contents.append({"role": "user", "parts": [{"text": prompt}]})

    body = json.dumps(
        {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 650},
        }
    ).encode("utf-8")

    candidates = [model] + [m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest") if m != model]
    last_err: Exception | None = None
    for cand in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand}:generateContent?key={api_key}"
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as exc:
            last_err = exc
            continue
    raise last_err or RuntimeError("Gemini call failed")


def _format_clean_policy_block(query: str, block: str) -> str:
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if not lines:
        return ""
    citation = lines[0] if lines[0].startswith("[") else ""
    body_lines = lines[2:] if len(lines) > 2 and "—" in lines[1] else lines[1:]
    q_words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
    ranked = sorted(
        body_lines,
        key=lambda ln: len(q_words & set(re.findall(r"[a-z0-9]{3,}", ln.lower()))),
        reverse=True,
    )
    chosen = ranked[:3] if len(ranked) > 3 else body_lines
    formatted = "\n".join(chosen)
    return f"{formatted}\n\n*Source: {citation}*" if citation else formatted


def _deterministic_synthesize(query: str, context_blocks: list[str], mcp_results: list[dict[str, Any]]) -> str:
    """Clean, conversational grounded fallback when no external LLM key is active."""
    sections: list[str] = []

    for call in mcp_results:
        tool = call.get("tool", "")
        res = call.get("result", {})
        if tool == "get_employee_leave_balance":
            if not res.get("found"):
                sections.append(f"I couldn't locate an employee profile for **{res.get('employee_id', 'that ID')}**.")
            else:
                sections.append(
                    f"Here is the live leave balance for **{res['full_name']} ({res['employee_id']})** — {res['role_title']}, {res['department']} ({res['office_location']}, Manager: {res['manager_name']}):\n"
                    f"- **Annual Leave:** {res['annual_leave_remaining']} days remaining ({res['annual_leave_used']} of {res['annual_leave_total']} used)\n"
                    f"- **Sick Leave:** {res['sick_leave_remaining']} days remaining (of {res['sick_leave_total']})\n"
                    f"- **Casual Leave:** {res['casual_leave_remaining']} days remaining (of {res['casual_leave_total']})"
                )
        elif tool == "get_employee_it_assets":
            if not res.get("found"):
                sections.append(f"I couldn't find IT hardware records for **{res.get('employee_id', 'that ID')}**.")
            else:
                emp = res["employee"]
                assets = res.get("assets", [])
                if not assets:
                    sections.append(f"There are currently no corporate IT assets assigned to **{emp['full_name']} ({emp['employee_id']})**.")
                else:
                    lines = [f"Here are the active corporate IT assets assigned to **{emp['full_name']} ({emp['employee_id']})**:"]
                    for a in assets:
                        lines.append(f"- **{a['model_name']}** ({a['device_type']}) — Asset `{a['asset_id']}`, Serial `{a['serial_number']}`, Status: **{a['status']}**")
                    sections.append("\n".join(lines))
        elif tool == "get_employee_tickets":
            tickets = res.get("tickets", [])
            if not tickets:
                sections.append(f"There are no open or historical helpdesk tickets on file for **{res.get('employee_id')}**.")
            else:
                lines = [f"Here are the helpdesk tickets on file for **{res.get('employee_id')}**:"]
                for t in tickets:
                    lines.append(f"- **`{t['ticket_id']}`** ({t['category']} · {t['priority']} · **{t['status']}**) — {t['summary']}")
                sections.append("\n".join(lines))
        elif tool in {"create_ticket", "request_software_access"}:
            if res.get("created"):
                sections.append(
                    f"Done! I've opened **{res['category']} ticket `{res['ticket_id']}`** ({res['priority']} priority, Status: **{res['status']}**) "
                    f"for **{res['employee_name']} ({res['employee_id']})**:\n"
                    f"> {res['summary']}\n\n"
                    f"You can track or update its status anytime in the **Tickets & Requests** tab."
                )
            else:
                sections.append(f"I couldn't create that ticket: {res.get('error', 'unknown error')}")
        elif tool == "apply_leave":
            if res.get("applied"):
                sections.append(
                    f"Your **{res['days']}-day {res['leave_type']} Leave** request (**`{res['request_id']}`**, starting `{res['start_date']}`) "
                    f"has been submitted for **{res['employee_name']} ({res['employee_id']})** and routed to **{res['approver']}** for approval.\n"
                    f"- **Remaining {res['leave_type']} balance:** {res['remaining_after']} days\n"
                    f"- **Reason:** {res['reason']}"
                )
            else:
                sections.append(f"Unable to submit leave request: **{res.get('error', 'Insufficient balance')}**")

    if context_blocks:
        clean_primary = _format_clean_policy_block(query, context_blocks[0])
        if clean_primary:
            sections.append(clean_primary)
        if len(context_blocks) > 1 and not mcp_results:
            extra = _format_clean_policy_block(query, context_blocks[1])
            if extra:
                sections.append(extra)

    if not sections:
        return (
            "I don't have information on that in our HR/IT policy documents or employee records. "
            "Please contact HR (People Operations) or raise an IT helpdesk ticket for further assistance."
        )

    return "\n\n".join(sections)
