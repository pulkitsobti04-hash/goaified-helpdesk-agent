<div align="center">

# Atlas Desk

**Zero-Trust Enterprise HR & IT Operations AI Platform**

[![Live App](https://img.shields.io/badge/Live%20Demo-atlas--desk--ai.vercel.app-000000?style=for-the-badge&logo=vercel&logoColor=white)](https://atlas-desk-ai.vercel.app)
[![Demo Video](https://img.shields.io/badge/Walkthrough-Watch%20Demo-111111?style=for-the-badge&logo=youtube&logoColor=white)](https://pulkitsobti04-hash.github.io/goaified-helpdesk-agent/)
[![Pytest](https://img.shields.io/badge/Automated%20Tests-28%2F28%20Passing-10b981?style=for-the-badge&logo=pytest&logoColor=white)](#verification--testing)
[![Database](https://img.shields.io/badge/Database-Neon%20PostgreSQL-336791?style=for-the-badge&logo=postgresql&logoColor=white)](#architecture)

*An autonomous HR & IT operations copilot built with **Gemini SSE Streaming**, **LangGraph**, **ChromaDB RAG**, **Neon PostgreSQL MCP Tools**, **Zero-Trust RBAC & Guardrails**, **Multimodal Vision IT Diagnostics**, **6-Language Localization**, and an interactive **Three.js 3D Security Vault**.*

</div>

---

## Overview

**Atlas Desk** enables employees to self-serve HR policies, check real-time leave balances, apply for PTO, diagnose IT hardware/VPN errors from screenshots, and provision software licenses without waiting on HR or IT queues — while enforcing strict role-based isolation, prompt-injection defense, and zero-PII redaction on every request.

Built by **[Pulkit Sobti](https://pulkit-sobti.vercel.app)** · [GitHub](https://github.com/pulkitsobti04-hash)

---

## Architecture

```mermaid
flowchart LR
    U["Employee / Manager / Admin<br/>(6-Language Chat · Voice · Screenshot)"] --> AUTH["Single-Session RBAC Auth<br/>(PBKDF2 + HMAC-SHA256)"]
    AUTH --> IG["Input Security Shield<br/>(Prompt Injection · PII · Off-Topic)"]
    IG -->|Blocked| AUD["DPDP Rule 6 Audit Log<br/>+ 3D Vault Red Deflection"]
    IG -->|Allowed| R["LangGraph Intent Router<br/>+ Multi-Turn Memory"]
    R --> RAG["ChromaDB Vector RAG<br/>(Handbooks + Live PDF/DOCX)"]
    R --> GOV["Zero-Trust MCP Tool Matrix<br/>(ALLOW · ASK_APPROVAL · DENY)"]
    R --> VIS["Gemini Vision Diagnostics<br/>(Screenshot-to-Fix IT Runbooks)"]
    GOV --> MCP["PostgreSQL MCP Server<br/>(Neon Cloud + SQLite Fallback)"]
    RAG & MCP & VIS --> LLM["Gemini Grounded Synthesizer<br/>(SSE Token Streaming)"]
    LLM --> OG["Output PII Redactor<br/>(PAN · Salary · Phone · Email)"]
    OG --> UI["Obsidian Liquid-Glass UI<br/>+ Three.js 3D Security Vault"]
```

---

## Core Capabilities

| Layer | Capabilities |
| :--- | :--- |
| **Conversational AI & Streaming** | Server-side **Gemini** engine (`gemini-3.5-flash-lite`) with **SSE token-by-token streaming**, multi-turn context memory, compound query execution (e.g., IT assets + Wi-Fi policy in one turn), and natural **English, Hindi, Hinglish, Spanish, French, and German** support. |
| **Zero-Trust Security & RBAC** | Mandatory single-session authentication (`PBKDF2-SHA256` + `HMAC-SHA256` Bearer tokens with server-side `active_session_id` revocation), strict 4-tier RBAC (`Employee`, `Manager`, `HR Admin`, `IT Admin`), cross-employee access blocking, prompt-injection defense, and automatic PII redaction (`PAN`, `salary`, `phone`). |
| **MCP Tool Governance Matrix** | Live admin-configurable policy engine (`ALLOW` / `ASK_APPROVAL` / `DENY`) enforced at execution time before any MCP tool runs, paired with **1-click India DPDP Act Rule 6 CSV/JSON audit exports**. |
| **Grounded Knowledge Base (RAG)** | **ChromaDB** semantic retrieval over reconciled enterprise handbooks plus **drag-and-drop PDF, DOCX, Markdown, and TXT policy upload** with instant chunking, source citations, and automated **Knowledge Gap** capture. |
| **Multimodal Vision Diagnostics** | Paste (`Ctrl+V`) or upload any VPN, Wi-Fi, or OS error screenshot (`POST /api/chat/vision`) for automated root-cause diagnosis grounded in internal IT runbooks and the employee's assigned hardware. |
| **Enterprise Ops Workflows** | Manager/Admin **Leave Approval & Balance Rollback**, interactive **Ticket Detail Drawer & Comment Threads**, **Software Access Provisioning**, **Voice (STT + TTS) Parity**, and **1-Click Employee Offboarding** (session revocation, asset recovery ticket, SaaS license reclamation). |
| **Persistent Cloud Storage** | Production deployment backed by **Neon PostgreSQL** with fast serverless connection pooling and zero-config local **SQLite** fallback for offline development and CI. |

---

## Project Structure

```text
goaified-helpdesk-agent/
├── app/
│   ├── main.py              # FastAPI server (SSE chat, vision, RBAC auth, workflows, exports)
│   ├── agent.py             # LangGraph orchestrator, compound tool planner, MCP governance
│   ├── llm.py               # Gemini / Groq grounded synthesizer & multimodal vision engine
│   ├── rag.py               # ChromaDB indexer, multilingual query expansion, PDF/DOCX parser
│   ├── guardrails.py        # Prompt-injection, cross-employee RBAC & Zero-PII redaction layer
│   ├── mcp_client.py        # Model Context Protocol stdio/direct client bridge
│   ├── config.py            # Environment & model configuration
│   └── web/index.html       # Obsidian Liquid-Glass UI, 6-language i18n & Three.js 3D Vault
├── mcp_server/
│   └── server.py            # MCP tool server, Neon Postgres / SQLite persistence & RBAC auth
├── docs/                    # Reconciled HR, IT, onboarding, WFH & holiday policy handbooks
├── db/init.sql              # PostgreSQL schema bootstrap
├── tests/test_agent.py      # 28 automated end-to-end tests (RAG, MCP, RBAC, Auth, Vision, Governance)
├── scripts/run_eval.py      # Evaluation runner
├── Dockerfile               # Container image
└── docker-compose.yml       # Local FastAPI + PostgreSQL stack
```

---

## Quick Start

### 1. Local Development

```bash
git clone https://github.com/pulkitsobti04-hash/goaified-helpdesk-agent.git
cd goaified-helpdesk-agent

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Add GEMINI_API_KEY (or GROQ_API_KEY) and optionally DATABASE_URL in .env

uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open **`http://127.0.0.1:8000`** in your browser.

### 2. Docker Compose (App + PostgreSQL)

```bash
docker compose up --build
```

---

## Environment Variables

| Variable | Required | Description |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | Recommended | Enables live Gemini streaming synthesis & Vision IT diagnostics |
| `GEMINI_MODEL` | Optional | Defaults to `gemini-3.5-flash-lite` |
| `GROQ_API_KEY` | Optional | Alternative server-side LLM provider |
| `DATABASE_URL` | Production | PostgreSQL connection string (Neon / Supabase); falls back to SQLite locally |
| `ATLAS_AUTH_SECRET` | Production | High-entropy HMAC secret for signing Bearer session tokens |
| `ATLAS_TOKEN_TTL_SECONDS` | Optional | Session lifetime in seconds (default: `31536000` — persistent until Sign Out) |

---

## Verification & Testing

Run the complete **28-test automated verification suite** covering RAG citations, compound queries, Hinglish & 6-language responses, cross-employee RBAC enforcement, IDOR & privilege-escalation blocking, Vision diagnostics, MCP tool governance, DPDP audit exports, and automated offboarding:

```bash
LLM_PROVIDER=local pytest -v
```

---

## Author

**Pulkit Sobti** — AI, Cybersecurity & Full-Stack Engineer  
[Portfolio](https://pulkit-sobti.vercel.app) · [GitHub](https://github.com/pulkitsobti04-hash) · [LinkedIn](https://www.linkedin.com/in/pulkit-sobti-a47384369)
