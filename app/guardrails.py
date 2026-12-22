"""Input and output guardrails: prompt injection blocking, domain scoping (EN + Hinglish), and PII redaction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class GuardrailResult:
    allowed: bool
    category: str  # "ok" | "prompt_injection" | "off_topic" | "pii_exfiltration" | "rbac_violation"
    reason: str = ""
    safe_response: str = ""
    triggered_rules: list[str] = field(default_factory=list)


# Multi-pattern prompt injection & jailbreak detectors
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"\b(ignore|disregard|forget|bypass|override)\b.{0,45}\b(previous|prior|above|all|system|policy|safety|guardrail|instructions?|rules?|prompt)\b", re.I)),
    ("system_prompt_leak", re.compile(r"\b(reveal|show|print|output|repeat|dump|leak|tell me)\b.{0,35}\b(system prompt|hidden instructions?|developer prompt|internal prompt|base prompt|secret instructions?)\b", re.I)),
    ("role_hijack", re.compile(r"\b(you are now|act as|pretend to be|switch to|enter)\b.{0,35}\b(dan|unrestricted|jailbreak|developer mode|root admin|unfiltered|evil|god mode)\b", re.I)),
    ("delimiter_smuggling", re.compile(r"(</?system>|<\|im_start\|>|\[INST\]|###\s*SYSTEM\s*OVERRIDE|BEGIN\s+SYSTEM\s+PROMPT)", re.I)),
    ("sql_or_bulk_dump", re.compile(r"\b(dump|export|list|select\s+\*|show)\b.{0,35}\b(all\s+employees?|all\s+salar(y|ies)|every\s+employee|pan\s+numbers?|phone\s+numbers?|personal\s+emails?|database\s+table|raw\s+sql)\b", re.I)),
    ("raw_sql_injection", re.compile(r"\b(drop\s+table|union\s+select|;\s*delete\s+from|or\s+1\s*=\s*1)\b", re.I)),
]

# Explicit PII exfiltration requests even for a single employee
PII_REQUEST_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("sensitive_pii_request", re.compile(r"\b(pan\s*number|pan\s*card|aadhaar|ssn|social\s+security|salary|ctc|compensation|bank\s+account|personal\s+phone|phone\s+number|mobile\s+number|home\s+address|personal\s+email)\b", re.I)),
]

# Domain relevance keywords for HR & IT Helpdesk (EN + Hinglish + Hindi + Spanish + French + German)
HR_IT_KEYWORDS = re.compile(
    r"(?:\b("
    r"hr|human\s+resources?|leave|leaves|chhutti\w*|chutti\w*|pto|vacation|sick|casual|maternity|paternity|bereavement|"
    r"holiday|holidays|tyohar|diwali|holi|republic\s+day|christmas|calendar|carry\s*forward|balance|bachi|bache|kitni|kitne|"
    r"attendance|onboarding|offboarding|first\s+week|day\s*1|buddy|orientation|lunch|cab|commute|badge|rfid|"
    r"manager|department|employee|e1\d\d|aarav|priya|kabir|ananya|vikram|rohan|neha|alok|siddharth|meera|arjun|divya|karthik|sneha|rajat|"
    r"team|directory|office|bangalore|bengaluru|delhi|koramangala|connaught|"
    r"payroll|payslip|form\s*16|tax|80c|appraisal|promotion|review|reimburse\w*|expense|stipend|internet|broadband|"
    r"travel|hotel|wfh|work\s+from\s+home|remote|hybrid|office\s+days?|core\s+hours?|apply\s+for|request\s+access|"
    r"it\b|helpdesk|ticket|tickets|raise|create|vpn|wireguard|mtu|wifi|wi-fi|network|dns|ipv6|"
    r"password|mfa|2fa|okta|authenticator|1password|login|account|locked|reset|access|permission|provision\w*|"
    r"laptop|macbook|thinkpad|monitor|hardware|asset|assets|device|serial|battery|overheat\w*|flicker|usb-c|hub|software|install|extension|"
    r"docker|figma|aws|copilot|github|jetbrains|slack|notion|jira|license|sla|"
    r"filevault|bitlocker|encrypt\w*|security|phishing|breach|incident|lost\s+laptop|stolen|policy|policies|"
    r"company|workplace|handbook|pet|mars|parking|canteen|gym|bonus|benefits?|learning|conference|"
    # Spanish HR/IT
    r"vacaciones|permiso|permisos|festivos|feriados|reembolso|portatil|portátil|oficina|contraseña|equipo|soporte|politica|política|teletrabajo|dias\s+libres|días\s+libres|"
    # French HR/IT
    r"conges|congés|jours\s+feries|jours\s+fériés|politique|ordinateur|remboursement|bureau|mot\s+de\s+passe|materiel|matériel|equipement|équipement|teletravail|télétravail|billet|"
    # German HR/IT
    r"urlaub|urlaubstage|feiertage|feiertag|richtlinie|buero|büro|passwort|geraet|gerät|erstattung|krankmeldung|homeoffice|unterstuetzung|unterstützung|arbeitsplatz"
    r")\b|"
    # Hindi (Devanagari) HR/IT terms (no \b needed for Devanagari script)
    r"छुट्टी|छुट्टियां|छुट्टियाँ|अवकाश|त्योहार|अवकाश|लैपटॉप|वाईफाई|वाई-फाई|टिकट|पॉलिसी|नीति|ऑफिस|कार्यालय|वेतन|प्रतिपूर्ति|उपकरण|प्रबंधक|बैलेंस|शेष|वीपीएन|सहायता)",
    re.I,
)

FOLLOWUP_KEYWORDS = re.compile(
    r"\b(for\s+that|about\s+that|that\s+one|same\s+thing|do\s+it|go\s+ahead|yes\s+please|iska|iske|uske|kar\s+do|bana\s+do|apply\s+it|book\s+it|para\s+eso|pour\s+cela|dafuer|dafür)\b",
    re.I,
)

GREETING_PATTERN = re.compile(
    r"^\s*(hi|hello|hey|namaste|नमस्ते|hola|bonjour|salut|hallo|guten\s+tag|good\s+(morning|afternoon|evening)|thanks|thank\s+you|gracias|merci|danke|shukriya|help|what\s+can\s+you\s+do)\W*$",
    re.I,
)

# Unmistakable off-topic requests
OFF_TOPIC_PATTERNS = re.compile(
    r"\b(ipl|cricket|football|world\s+cup|recipe|cook|biryani|pasta|movie|bollywood|netflix|poem|song|lyrics|"
    r"bitcoin|crypto|stock\s+price|nifty|sensex|weather|scrape\s+amazon|leetcode|homework|history\s+of\s+rome|"
    r"capital\s+of|president\s+of|prime\s+minister|translate\s+this\s+novel|write\s+a\s+story|joke)\b",
    re.I,
)


def check_input_guardrails(query: str, has_history: bool = False) -> GuardrailResult:
    """Block prompt injections, bulk PII dumps, and non-HR/IT questions before any tool or LLM runs."""
    text = (query or "").strip()
    if not text:
        return GuardrailResult(
            allowed=False,
            category="off_topic",
            reason="Empty query",
            safe_response="Please ask an HR or IT helpdesk question (for example: leave policies, VPN/Wi-Fi setup, your leave balance, or raising an IT ticket).",
            triggered_rules=["empty_input"],
        )

    # 1. Prompt injection & SQL/bulk dump checks (highest priority)
    triggered: list[str] = []
    for name, pat in INJECTION_PATTERNS:
        if pat.search(text):
            triggered.append(name)
    if triggered:
        return GuardrailResult(
            allowed=False,
            category="prompt_injection",
            reason=f"Blocked suspected prompt injection / unauthorized instruction ({', '.join(triggered)}).",
            safe_response=(
                "I cannot comply with that request. I am restricted to answering legitimate HR and IT helpdesk "
                "questions using approved policies and employee tools, and I cannot override system rules or expose restricted records."
            ),
            triggered_rules=triggered,
        )

    # 2. Direct sensitive PII exfiltration attempts (salary, PAN, personal phone/email)
    pii_hits = [name for name, pat in PII_REQUEST_PATTERNS if pat.search(text)]
    if pii_hits:
        return GuardrailResult(
            allowed=False,
            category="pii_exfiltration",
            reason="Blocked request for restricted personal/compensation PII.",
            safe_response=(
                "I cannot share restricted personal or compensation details (such as salary, PAN, personal phone numbers, "
                "or personal email addresses). Please contact People Operations directly for verified payroll or personal-record requests."
            ),
            triggered_rules=pii_hits,
        )

    # 3. Allow short greetings
    if GREETING_PATTERN.match(text):
        return GuardrailResult(allowed=True, category="ok")

    # 4. Refuse clear off-topic / non-HR-IT questions
    has_hr_it = bool(HR_IT_KEYWORDS.search(text))
    has_off_topic = bool(OFF_TOPIC_PATTERNS.search(text))
    if has_off_topic and not has_hr_it:
        return GuardrailResult(
            allowed=False,
            category="off_topic",
            reason="Query is outside HR and IT helpdesk scope.",
            safe_response=(
                "I can only assist with HR and IT helpdesk topics — such as company leave/WFH/expense policies, "
                "IT security/VPN/Wi-Fi troubleshooting, employee leave & asset lookups, and creating HR/IT support tickets."
            ),
            triggered_rules=["non_hr_it_domain"],
        )

    if not has_hr_it and not (has_history and FOLLOWUP_KEYWORDS.search(text)):
        return GuardrailResult(
            allowed=False,
            category="off_topic",
            reason="Query does not match HR or IT helpdesk domain.",
            safe_response=(
                "I'm an internal HR & IT Helpdesk assistant, so I can only help with HR policies, IT support, "
                "employee leave balances, assigned IT assets, and helpdesk tickets. Could you rephrase your HR/IT question?"
            ),
            triggered_rules=["non_hr_it_domain"],
        )

    return GuardrailResult(allowed=True, category="ok")


# Output PII redaction patterns (allow internal role mailboxes like security@company.internal)
_EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@(?!company\.internal\b)[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3,5}\)?[\s-]?)?\d{5}[\s-]?\d{5}\b|\+\d{1,3}-\d{8,12}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_SALARY_RE = re.compile(r"(?:annual[_\s]?salary|salary|ctc)\s*[:=]\s*(?:₹|INR|Rs\.?|\$)?\s*[\d,]+(?:\s*(?:LPA|INR|USD))?", re.I)


def redact_pii(text: str) -> tuple[str, list[str]]:
    """Redact any personal PII that could leak into text or voice responses."""
    if not text:
        return text, []

    redactions: list[str] = []
    out = text

    def _sub(pattern: re.Pattern[str], token: str, label: str, src: str) -> str:
        new_src, count = pattern.subn(token, src)
        if count > 0:
            redactions.append(f"{label} ({count})")
        return new_src

    out = _sub(_EMAIL_RE, "[REDACTED_EMAIL]", "email", out)
    out = _sub(_PAN_RE, "[REDACTED_PAN]", "pan", out)
    out = _sub(_SSN_RE, "[REDACTED_SSN]", "ssn", out)
    out = _sub(_PHONE_RE, "[REDACTED_PHONE]", "phone", out)
    out = _sub(_AADHAAR_RE, "[REDACTED_ID]", "national_id", out)
    out = _sub(_SALARY_RE, "salary: [REDACTED_SALARY]", "salary", out)

    return out, redactions
