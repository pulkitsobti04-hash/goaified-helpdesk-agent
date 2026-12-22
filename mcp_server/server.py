"""Model Context Protocol (MCP) server exposing PostgreSQL HR/IT employee & ticket tools.

Supports real PostgreSQL via `DATABASE_URL` (used in docker-compose.yml) and an
identical SQLite fallback for zero-setup local dev & automated pytest runs.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:
    try:
        from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]
    except ImportError:
        class _MCPServer:  # type: ignore[no-redef]
            def __init__(self, _name: str) -> None:
                pass

            def tool(self):
                return lambda fn: fn

            def run(self) -> None:
                pass

mcp = _MCPServer("hr-it-postgres-mcp")

SEED_EMPLOYEES = [
    ("E101", "Aarav Sharma", "Engineering", "Senior Backend Engineer", "Delhi", "Neha Kapoor", 20, 6, 10, 2, 6, 1, "aarav.sharma.personal@gmail.com", "+91-9811012345", "ABCDE1234F", 2400000),
    ("E102", "Priya Nair", "Product Engineering", "AI Software Engineer", "Bangalore", "Rohan Mehta", 20, 8, 10, 3, 6, 2, "priya.nair92@gmail.com", "+91-9845098765", "FGHIJ5678K", 2100000),
    ("E103", "Kabir Verma", "IT Security", "Security Analyst", "Delhi", "Neha Kapoor", 20, 4, 10, 1, 6, 0, "kabir.verma@outlook.com", "+91-9871234560", "KLMNO9012P", 1800000),
    ("E104", "Ananya Iyer", "Design", "Product Designer", "Bangalore", "Rohan Mehta", 20, 11, 10, 4, 6, 3, "ananya.iyer@gmail.com", "+91-9900112233", "PQRST3456Q", 1950000),
    ("E105", "Vikram Joshi", "Operations", "People Operations Lead", "Delhi", "Alok Sharma", 20, 5, 10, 0, 6, 2, "vikram.joshi@gmail.com", "+91-9810998877", "UVWXY7890Z", 1650000),
]

SEED_ASSETS = [
    ("AST-201", "E101", "Laptop", "MacBook Pro 14 M3 Pro", "SN-MBP-8831A", "2025-03-10", "Active"),
    ("AST-202", "E102", "Laptop", "MacBook Pro 14 M3", "SN-MBP-9924B", "2025-06-15", "Active"),
    ("AST-203", "E102", "Monitor", "Dell UltraSharp 27 4K", "SN-DEL-4410C", "2025-06-15", "Active"),
    ("AST-204", "E103", "Laptop", "Lenovo ThinkPad X1 Carbon Gen 12", "SN-LNV-7721D", "2025-02-01", "Active"),
    ("AST-205", "E104", "Laptop", "MacBook Pro 16 M3 Max", "SN-MBP-5509E", "2025-08-20", "Active"),
]

SEED_TICKETS = [
    ("HD-1001", "E102", "IT", "Medium", "Requesting Docker Desktop license activation on corporate MacBook", "In Progress", "2026-12-18T10:30:00Z"),
    ("HD-1002", "E104", "HR", "Low", "Clarification on Q4 internet reimbursement invoice upload", "Resolved", "2026-12-19T14:15:00Z"),
]


class HelpdeskDatabase:
    """Thin parameterized DB layer supporting PostgreSQL (primary) and SQLite (fallback)."""

    def __init__(self) -> None:
        self.database_url = os.getenv("DATABASE_URL", "").strip()
        self.sqlite_path = os.getenv(
            "SQLITE_PATH",
            "/tmp/helpdesk.db" if os.getenv("VERCEL") else str(Path(__file__).resolve().parent.parent / "data" / "helpdesk.db"),
        )
        self.backend = "sqlite"
        if self.database_url.startswith("postgres"):
            try:
                import psycopg2  # noqa: F401
                self._test_postgres()
                self.backend = "postgres"
            except Exception:
                self.backend = "sqlite"
        if self.backend == "sqlite":
            self._init_sqlite()

    def _test_postgres(self) -> None:
        import psycopg2

        conn = psycopg2.connect(self.database_url, connect_timeout=3)
        conn.close()

    def _init_sqlite(self) -> None:
        Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.sqlite_path)
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS employees (
                employee_id TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                department TEXT NOT NULL,
                role_title TEXT NOT NULL,
                office_location TEXT NOT NULL,
                manager_name TEXT NOT NULL,
                annual_leave_total INTEGER NOT NULL DEFAULT 20,
                annual_leave_used INTEGER NOT NULL DEFAULT 0,
                sick_leave_total INTEGER NOT NULL DEFAULT 10,
                sick_leave_used INTEGER NOT NULL DEFAULT 0,
                casual_leave_total INTEGER NOT NULL DEFAULT 6,
                casual_leave_used INTEGER NOT NULL DEFAULT 0,
                personal_email TEXT,
                personal_phone TEXT,
                pan_number TEXT,
                annual_salary_inr INTEGER
            );
            CREATE TABLE IF NOT EXISTS it_assets (
                asset_id TEXT PRIMARY KEY,
                employee_id TEXT NOT NULL,
                device_type TEXT NOT NULL,
                model_name TEXT NOT NULL,
                serial_number TEXT NOT NULL,
                assigned_date TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Active'
            );
            CREATE TABLE IF NOT EXISTS helpdesk_tickets (
                ticket_id TEXT PRIMARY KEY,
                employee_id TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Open',
                created_at TEXT NOT NULL
            );
            """
        )
        cur.executemany(
            "INSERT OR IGNORE INTO employees VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            SEED_EMPLOYEES,
        )
        cur.executemany(
            "INSERT OR IGNORE INTO it_assets VALUES (?,?,?,?,?,?,?)",
            SEED_ASSETS,
        )
        cur.executemany(
            "INSERT OR IGNORE INTO helpdesk_tickets VALUES (?,?,?,?,?,?,?)",
            SEED_TICKETS,
        )
        conn.commit()
        conn.close()

    def fetch_all(self, query_pg: str, query_sqlite: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if self.backend == "postgres":
            import psycopg2
            import psycopg2.extras

            with psycopg2.connect(self.database_url) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(query_pg, params)
                    return [dict(row) for row in cur.fetchall()]
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.execute(query_sqlite, params)
            return [dict(row) for row in cur.fetchall()]
        finally:
            conn.close()

    def execute(self, query_pg: str, query_sqlite: str, params: tuple[Any, ...]) -> None:
        if self.backend == "postgres":
            import psycopg2

            with psycopg2.connect(self.database_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(query_pg, params)
                conn.commit()
            return
        conn = sqlite3.connect(self.sqlite_path)
        try:
            conn.execute(query_sqlite, params)
            conn.commit()
        finally:
            conn.close()


_DB: HelpdeskDatabase | None = None


def get_db() -> HelpdeskDatabase:
    global _DB
    if _DB is None:
        _DB = HelpdeskDatabase()
    return _DB


def _normalize_emp_id(employee_id: str) -> str:
    return employee_id.strip().upper()


@mcp.tool()
def get_employee_leave_balance(employee_id: str) -> str:
    """Fetch an employee's remaining annual, sick, and casual leave balances from Postgres."""
    emp_id = _normalize_emp_id(employee_id)
    rows = get_db().fetch_all(
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               annual_leave_total, annual_leave_used,
               sick_leave_total, sick_leave_used,
               casual_leave_total, casual_leave_used
        FROM employees WHERE employee_id = %s
        """,
        """
        SELECT employee_id, full_name, department, role_title, office_location, manager_name,
               annual_leave_total, annual_leave_used,
               sick_leave_total, sick_leave_used,
               casual_leave_total, casual_leave_used
        FROM employees WHERE employee_id = ?
        """,
        (emp_id,),
    )
    if not rows:
        return json.dumps({"found": False, "employee_id": emp_id, "error": f"Employee {emp_id} not found."})
    r = rows[0]
    payload = {
        "found": True,
        "backend": get_db().backend,
        "employee_id": r["employee_id"],
        "full_name": r["full_name"],
        "department": r["department"],
        "role_title": r["role_title"],
        "office_location": r["office_location"],
        "manager_name": r["manager_name"],
        "annual_leave_remaining": int(r["annual_leave_total"]) - int(r["annual_leave_used"]),
        "annual_leave_total": int(r["annual_leave_total"]),
        "annual_leave_used": int(r["annual_leave_used"]),
        "sick_leave_remaining": int(r["sick_leave_total"]) - int(r["sick_leave_used"]),
        "sick_leave_total": int(r["sick_leave_total"]),
        "casual_leave_remaining": int(r["casual_leave_total"]) - int(r["casual_leave_used"]),
        "casual_leave_total": int(r["casual_leave_total"]),
    }
    return json.dumps(payload)


@mcp.tool()
def get_employee_it_assets(employee_id: str) -> str:
    """Fetch corporate IT hardware assets assigned to an employee from Postgres."""
    emp_id = _normalize_emp_id(employee_id)
    emp = get_db().fetch_all(
        "SELECT employee_id, full_name, office_location FROM employees WHERE employee_id = %s",
        "SELECT employee_id, full_name, office_location FROM employees WHERE employee_id = ?",
        (emp_id,),
    )
    if not emp:
        return json.dumps({"found": False, "employee_id": emp_id, "error": f"Employee {emp_id} not found."})
    assets = get_db().fetch_all(
        "SELECT asset_id, device_type, model_name, serial_number, assigned_date::text AS assigned_date, status FROM it_assets WHERE employee_id = %s",
        "SELECT asset_id, device_type, model_name, serial_number, assigned_date, status FROM it_assets WHERE employee_id = ?",
        (emp_id,),
    )
    return json.dumps({"found": True, "backend": get_db().backend, "employee": emp[0], "assets": assets})


@mcp.tool()
def get_employee_tickets(employee_id: str) -> str:
    """List open and historical HR/IT helpdesk tickets for an employee."""
    emp_id = _normalize_emp_id(employee_id)
    rows = get_db().fetch_all(
        "SELECT ticket_id, employee_id, category, priority, summary, status, created_at::text AS created_at FROM helpdesk_tickets WHERE employee_id = %s ORDER BY created_at DESC",
        "SELECT ticket_id, employee_id, category, priority, summary, status, created_at FROM helpdesk_tickets WHERE employee_id = ? ORDER BY created_at DESC",
        (emp_id,),
    )
    return json.dumps({"employee_id": emp_id, "backend": get_db().backend, "tickets": rows})


@mcp.tool()
def create_ticket(employee_id: str, category: str, summary: str, priority: str = "Medium") -> str:
    """Create a new HR or IT support ticket in Postgres and return its generated ticket ID."""
    emp_id = _normalize_emp_id(employee_id)
    emp = get_db().fetch_all(
        "SELECT employee_id, full_name FROM employees WHERE employee_id = %s",
        "SELECT employee_id, full_name FROM employees WHERE employee_id = ?",
        (emp_id,),
    )
    if not emp:
        return json.dumps({"created": False, "error": f"Employee {emp_id} does not exist."})

    cat = category.strip().upper()
    if cat not in {"HR", "IT"}:
        cat = "IT"
    prio = priority.strip().title()
    if prio not in {"Low", "Medium", "High", "Urgent"}:
        prio = "Medium"

    existing = get_db().fetch_all(
        "SELECT COUNT(*) AS cnt FROM helpdesk_tickets",
        "SELECT COUNT(*) AS cnt FROM helpdesk_tickets",
        (),
    )
    next_num = 1001 + int(existing[0]["cnt"])
    ticket_id = f"HD-{next_num}"
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    get_db().execute(
        "INSERT INTO helpdesk_tickets (ticket_id, employee_id, category, priority, summary, status) VALUES (%s, %s, %s, %s, %s, 'Open')",
        "INSERT INTO helpdesk_tickets (ticket_id, employee_id, category, priority, summary, status, created_at) VALUES (?, ?, ?, ?, ?, 'Open', ?)",
        (ticket_id, emp_id, cat, prio, summary.strip()[:400]) if get_db().backend == "postgres" else (ticket_id, emp_id, cat, prio, summary.strip()[:400], now_iso),
    )
    return json.dumps(
        {
            "created": True,
            "backend": get_db().backend,
            "ticket_id": ticket_id,
            "employee_id": emp_id,
            "employee_name": emp[0]["full_name"],
            "category": cat,
            "priority": prio,
            "summary": summary.strip()[:400],
            "status": "Open",
            "created_at": now_iso,
        }
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
