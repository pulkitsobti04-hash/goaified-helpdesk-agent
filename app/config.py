"""Central configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


_ON_VERCEL = bool(os.getenv("VERCEL"))


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "")
    sqlite_path: str = os.getenv(
        "SQLITE_PATH",
        "/tmp/helpdesk.db" if _ON_VERCEL else str(PROJECT_ROOT / "data" / "helpdesk.db"),
    )
    chroma_persist_dir: str = os.getenv(
        "CHROMA_PERSIST_DIR",
        "/tmp/chroma" if _ON_VERCEL else str(PROJECT_ROOT / "data" / "chroma"),
    )
    docs_dir: str = os.getenv("DOCS_DIR", str(PROJECT_ROOT / "docs"))
    llm_provider: str = os.getenv("LLM_PROVIDER", "auto").lower()
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    use_mcp_stdio: bool = os.getenv("USE_MCP_STDIO", "false" if _ON_VERCEL else "true").lower() == "true"


def get_settings() -> Settings:
    return Settings()
