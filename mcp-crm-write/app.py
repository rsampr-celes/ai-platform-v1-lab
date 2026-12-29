"""Governed Connectivity — Internal MCP Server & Shared CRM Write API (v1 Lab)

Runs as: sa-conn-mcp-crm@<your-gcp-project-id>.iam.gserviceaccount.com
Responsibilities:
- One governed write path for business SaaS (CRM).
- ONLY component allowed to read CRM write credentials from Secret Manager.
- Exposes strict read vs. write-gated MCP tool schemas.
- Enforces idempotency keys (deduplication) and explicit HITL approval_id on writes.
- Note: Uses in-memory store for the v1 lab; replace with PostgreSQL/Firestore in prod.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("mcp-crm-write")

app = FastAPI(title="Internal MCP & Shared CRM Write API (v1 Lab)", version="1.0.0")

HAS_CRM_SECRET = bool(os.getenv("CRM_API_KEY"))

# Sandbox CRM store + idempotency ledger (v1 in-memory demo)
CRM_CONTACTS: dict[str, dict[str, Any]] = {
    "acme.example": {
        "account_id": "ACCT-1001",
        "domain": "acme.example",
        "name": "Acme Corp",
        "tier": "enterprise",
        "notes": ["Initial onboarding complete."],
        "updated_at": "2026-12-01T10:00:00+00:00",
    }
}
IDEMPOTENCY_LEDGER: dict[str, dict[str, Any]] = {}

TOOL_CATALOG = [
    {
        "name": "crm_search_contacts",
        "access": "read",
        "requires_approval": False,
        "description": "Read-only lookup of a CRM account by domain.",
        "input_schema": {
            "type": "object",
            "properties": {"domain": {"type": "string"}},
            "required": ["domain"],
        },
    },
    {
        "name": "crm_upsert_contact",
        "access": "write",
        "requires_approval": True,
        "description": "Appends a governed note to a CRM account. Requires idempotency_key and HITL approval_id.",
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "note": {"type": "string"},
                "idempotency_key": {"type": "string"},
                "approval_id": {"type": "string"},
            },
            "required": ["domain", "note", "idempotency_key", "approval_id"],
        },
    },
]


class McpCallRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


def log_event(severity: str, event: str, **fields: object) -> None:
    payload = {
        "severity": severity,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": "mcp-crm-write",
        "event": event,
        **fields,
    }
    logger.info(json.dumps(payload))


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "mcp-crm-write",
        "crm_secret_loaded_from_secret_manager": HAS_CRM_SECRET,
        "contacts_count": len(CRM_CONTACTS),
        "idempotency_keys_recorded": len(IDEMPOTENCY_LEDGER),
    }


@app.get("/mcp/tools")
def list_tools() -> dict[str, object]:
    return {"protocol": "internal-mcp-v1", "tools": TOOL_CATALOG}


@app.post("/mcp/call")
def call_tool(
    req: McpCallRequest,
    x_agent_id: str = Header(..., alias="X-Agent-Id"),
    x_owner: str = Header(..., alias="X-Owner"),
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-Id"),
) -> dict[str, object]:
    corr_id = x_correlation_id or str(uuid.uuid4())

    if req.tool_name == "crm_search_contacts":
        domain = str(req.arguments.get("domain", "")).strip().lower()
        if not domain:
            raise HTTPException(status_code=400, detail="Missing required argument: domain")
        record = CRM_CONTACTS.get(domain)
        log_event(
            "INFO",
            "mcp_tool_read",
            agent_id=x_agent_id,
            owner=x_owner,
            correlation_id=corr_id,
            tool_name=req.tool_name,
            target_system="crm",
            found=record is not None,
        )
        return {"correlation_id": corr_id, "tool_name": req.tool_name, "found": record is not None, "record": record}

    if req.tool_name == "crm_upsert_contact":
        domain = str(req.arguments.get("domain", "")).strip().lower()
        note = str(req.arguments.get("note", "")).strip()
        idem_key = str(req.arguments.get("idempotency_key", "")).strip()
        approval_id = str(req.arguments.get("approval_id", "")).strip()

        if not (domain and note and idem_key):
            raise HTTPException(status_code=400, detail="domain, note, and idempotency_key are required.")
        if not approval_id:
            log_event(
                "WARNING",
                "mcp_write_blocked_missing_hitl_approval",
                agent_id=x_agent_id,
                owner=x_owner,
                correlation_id=corr_id,
                tool_name=req.tool_name,
                target_system="crm",
                idempotency_key=idem_key,
            )
            raise HTTPException(status_code=403, detail="HITL guardrail: approval_id is required for CRM writes.")

        # Idempotency check (prevents duplicate CRM writes on retry)
        if idem_key in IDEMPOTENCY_LEDGER:
            cached = IDEMPOTENCY_LEDGER[idem_key]
            log_event(
                "INFO",
                "mcp_write_deduplicated",
                agent_id=x_agent_id,
                owner=x_owner,
                correlation_id=corr_id,
                tool_name=req.tool_name,
                target_system="crm",
                idempotency_key=idem_key,
            )
            return {
                "correlation_id": corr_id,
                "tool_name": req.tool_name,
                "deduplicated": True,
                "record": cached,
            }

        now = datetime.now(timezone.utc).isoformat()
        account = CRM_CONTACTS.get(domain)
        if not account:
            account = {
                "account_id": f"ACCT-{1000 + len(CRM_CONTACTS) + 1}",
                "domain": domain,
                "name": domain.split(".")[0].title(),
                "tier": "standard",
                "notes": [],
                "updated_at": now,
            }
            CRM_CONTACTS[domain] = account

        account["notes"].append(f"[{now}] ({approval_id}) {note}")
        account["updated_at"] = now
        IDEMPOTENCY_LEDGER[idem_key] = account

        log_event(
            "INFO",
            "mcp_write_committed",
            agent_id=x_agent_id,
            owner=x_owner,
            correlation_id=corr_id,
            tool_name=req.tool_name,
            target_system="crm",
            account_id=account["account_id"],
            idempotency_key=idem_key,
            approval_id=approval_id,
            deduplicated=False,
        )
        return {
            "correlation_id": corr_id,
            "tool_name": req.tool_name,
            "deduplicated": False,
            "record": account,
        }

    log_event(
        "WARNING",
        "mcp_unknown_tool",
        agent_id=x_agent_id,
        owner=x_owner,
        correlation_id=corr_id,
        tool_name=req.tool_name,
    )
    raise HTTPException(status_code=404, detail=f"Tool '{req.tool_name}' is not registered.")
