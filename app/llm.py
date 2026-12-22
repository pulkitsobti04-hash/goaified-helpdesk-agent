"""Pluggable LLM synthesis & streaming layer (Gemini / Groq / OpenAI / Anthropic + grounded fallback)."""

from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Iterator

from app.config import Settings

SYSTEM_PROMPT = (
    "You are Atlas Desk, an executive-grade Enterprise HR & IT Operations AI assistant (on par with Moveworks, Glean, and Leena AI). "
    "Respond in natural, concise, warm prose — lead with the direct answer first, then crisp bullets if helpful. "
    "If the employee writes in Hinglish (Hindi + English), reply naturally in clear, friendly Hinglish/English matching their tone while keeping numbers and citations exact. "
    "When a query has multiple parts (for example, hardware assets AND Wi-Fi troubleshooting, or leave balance AND policy rules), clearly address EVERY part in one cohesive response. "
    "Strictly ground every factual claim in the provided company handbook excerpts and verified MCP database tool results. "
    "NEVER guess or invent policy numbers (such as holiday counts, stipends, or leave limits) if they are not explicitly present in the provided excerpts. "
    "Cite handbook sources inline cleanly as [filename § Section]. "
    "Never dump raw unedited markdown headings or raw JSON. Never invent policies or employee data. "
    "If the context lacks the answer, say so honestly and offer to open an HR/IT ticket. "
    "Never expose personal email addresses, phone numbers, PAN/SSN/Aadhaar, or salary figures."
)


_LANGUAGE_INSTRUCTIONS = {
    "en": "Respond in clear, executive English.",
    "hi": "Respond naturally in pure Hindi using Devanagari script (हिंदी), keeping technical terms (VPN, MacBook, ticket IDs) and [filename § Section] citations clear and exact.",
    "hinglish": "Respond naturally in friendly, conversational Hinglish (Hindi written in Roman script mixed naturally with English), keeping all numbers and [filename § Section] citations exact.",
    "es": "Respond naturally in clear, professional Spanish (Español), keeping all numbers, IDs, and [filename § Section] citations exact.",
    "fr": "Respond naturally in clear, professional French (Français), keeping all numbers, IDs, and [filename § Section] citations exact.",
    "de": "Respond naturally in clear, professional German (Deutsch), keeping all numbers, IDs, and [filename § Section] citations exact.",
}


def synthesize_answer(
    query: str,
    context_blocks: list[str],
    mcp_results: list[dict[str, Any]],
    settings: Settings,
    history: list[dict[str, str]] | None = None,
    active_employee: dict[str, Any] | None = None,
    llm_override: dict[str, str] | None = None,
    language: str = "en",
) -> tuple[str, str]:
    """Return (answer_text, provider_used)."""
    prompt = _build_user_prompt(query, context_blocks, mcp_results, active_employee, language=language)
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


def stream_gemini_tokens(
    api_key: str,
    model: str,
    prompt: str,
    history: list[dict[str, str]] | None = None,
) -> Iterator[str]:
    """Yield live SSE text deltas from Gemini streamGenerateContent."""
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
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 700},
        }
    ).encode("utf-8")

    candidates = [model] + [m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest") if m != model]
    last_err: Exception | None = None
    for cand in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand}:streamGenerateContent?alt=sse&key={api_key}"
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == "[DONE]":
                        continue
                    chunk = json.loads(data_str)
                    parts = chunk.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    for p in parts:
                        if p.get("text"):
                            yield p["text"]
            return
        except Exception as exc:
            last_err = exc
            continue
    if last_err:
        raise last_err


def _resolve_provider(settings: Settings, override: dict[str, str] | None = None) -> tuple[str, str, str]:
    if override and override.get("api_key"):
        prov = (override.get("provider") or "gemini").lower().strip()
        key = override["api_key"].strip()
        default_models = {
            "groq": settings.groq_model,
            "gemini": settings.gemini_model,
            "openai": settings.openai_model,
            "anthropic": settings.anthropic_model,
        }
        return prov, key, (override.get("model") or default_models.get(prov, settings.gemini_model)).strip()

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
    language: str = "en",
) -> str:
    parts = []
    if active_employee:
        parts.append(
            f"Signed-in Employee: {active_employee.get('full_name')} ({active_employee.get('employee_id')}), "
            f"Role: {active_employee.get('access_role', 'Employee')} ({active_employee.get('role_title')}), "
            f"Department: {active_employee.get('department')}, Office: {active_employee.get('office_location')}, Manager: {active_employee.get('manager_name')}."
        )
    parts.append(f"Employee Question: {query}")
    if mcp_results:
        parts.append("Verified Live Database Tool Results (MCP):\n" + json.dumps(mcp_results, indent=2))
    if context_blocks:
        parts.append("Retrieved Company Handbook Excerpts:\n" + "\n\n---\n\n".join(context_blocks))
    lang_note = _LANGUAGE_INSTRUCTIONS.get((language or "en").lower().strip(), _LANGUAGE_INSTRUCTIONS["en"])
    parts.append(
        f"Preferred Response Language: {lang_note}\n"
        "Synthesize a clean, cohesive, direct answer addressing every part of the question, with inline [filename § Section] citations for handbook facts."
    )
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

    body = json.dumps({"model": model, "temperature": 0.2, "max_tokens": 700, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "AtlasDesk/3.0",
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

    body = json.dumps({"model": model, "max_tokens": 700, "system": SYSTEM_PROMPT, "messages": messages}).encode("utf-8")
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
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 700},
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
        if res.get("rbac_denied"):
            sections.append(res.get("error", "Access denied by RBAC policy."))
            continue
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
                    f"Done! I've opened **{res['category']} ticket `{res['ticket_id']}`** ({res['priority']} priority, Status: **{res['status']}**, SLA: {res.get('sla_target', '4 hrs SLA')}) "
                    f"for **{res['employee_name']} ({res['employee_id']})**:\n"
                    f"> {res['summary']}\n\n"
                    f"Assigned to **{res.get('assignee', 'Support Desk')}** — track or comment anytime in **Tickets & Requests**."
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


def analyze_it_screenshot(
    image_b64: str,
    mime_type: str,
    user_note: str,
    context_blocks: list[str],
    employee_assets: list[dict[str, Any]],
    settings: Settings,
    active_employee: dict[str, Any] | None = None,
    llm_override: dict[str, str] | None = None,
    language: str = "en",
) -> tuple[str, str]:
    """Multimodal IT Diagnostics: analyze uploaded error screenshot with Gemini Vision + IT Runbooks."""
    provider, api_key, model = _resolve_provider(settings, llm_override)
    lang_note = _LANGUAGE_INSTRUCTIONS.get((language or "en").lower().strip(), _LANGUAGE_INSTRUCTIONS["en"])

    prompt_parts = [
        "You are analyzing an employee's IT/HR error screenshot.",
        f"Employee note: {user_note or 'Please diagnose this error screenshot and provide exact troubleshooting steps.'}",
    ]
    if active_employee:
        prompt_parts.append(
            f"Employee: {active_employee.get('full_name')} ({active_employee.get('employee_id')}), Office: {active_employee.get('office_location')}."
        )
    if employee_assets:
        prompt_parts.append("Employee Assigned IT Hardware:\n" + json.dumps(employee_assets, indent=2))
    if context_blocks:
        prompt_parts.append("Relevant Company IT Runbook Excerpts:\n" + "\n\n---\n\n".join(context_blocks))
    prompt_parts.append(
        f"Preferred Response Language: {lang_note}\n"
        "Respond cleanly with:\n"
        "1. **Detected Error / Issue** (quote the exact error code or UI symptom visible in the screenshot).\n"
        "2. **Step-by-Step Fix** (grounded in the IT runbook with inline [filename § Section] citations where applicable).\n"
        "3. **Next Step** (offer to open an IT support ticket if the fix does not resolve it).\n"
        "Never expose personal email addresses, phone numbers, PAN, or salaries even if visible in the image."
    )
    prompt_text = "\n\n".join(prompt_parts)

    if provider == "gemini" and api_key:
        body = json.dumps(
            {
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt_text},
                            {"inline_data": {"mime_type": mime_type or "image/png", "data": image_b64}},
                        ],
                    }
                ],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 750},
            }
        ).encode("utf-8")
        candidates = [model] + [m for m in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-flash-latest") if m != model]
        for cand in candidates:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand}:generateContent?key={api_key}"
            try:
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=28) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if text:
                        return text, f"gemini-vision:{cand}"
            except Exception:
                continue

    # Grounded offline fallback (used in deterministic tests or if API unavailable)
    hw_str = ", ".join(a.get("model_name", "Corporate device") for a in employee_assets) if employee_assets else "your assigned workstation"
    cites = ""
    if context_blocks:
        first_line = context_blocks[0].splitlines()[0]
        cites = f" {first_line}"
    return (
        f"**Screenshot Received for IT Diagnostics** (`{mime_type}`)\n\n"
        f"- **Device Context:** Checked against **{hw_str}**.\n"
        f"- **User Note:** {user_note or 'Visual error diagnostic requested.'}\n"
        f"- **Recommended Runbook Steps:** Verify `Atlas-Corp-5G` Wi-Fi / WireGuard VPN MTU (`1380`), clear stale Okta/Keychain tokens, and restart the affected service{cites}.\n"
        f"- If the issue persists, click below to raise a High-priority IT Support ticket with this diagnosis attached."
    ), "vision-grounded-local"
