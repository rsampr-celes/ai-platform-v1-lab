"""Runtime - Sample FastAPI Agent (v1 Lab)

Runs as: sa-runtime-agent-sample@<your-gcp-project-id>.iam.gserviceaccount.com
Security posture:
- Holds ZERO LLM keys, ZERO CRM secrets, ZERO Secret Manager access, ZERO Vertex AI access.
- Authenticates to ai-gateway and mcp-crm-write via Cloud Run Google-signed ID tokens.
- Enforces HITL gate: returns 'pending_human_approval' unless approved=true + approval_id is supplied.
- Generates deterministic SHA-256 idempotency_key so retries cannot duplicate CRM writes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("runtime-agent-sample")

app = FastAPI(title="Sample Bounded Agent (v1 Lab)", version="1.0.0")

AGENT_ID = os.getenv("AGENT_ID", "sample-support-agent")
OWNER = os.getenv("OWNER", "internal-it")
AI_GATEWAY_URL = os.getenv("AI_GATEWAY_URL", "").rstrip("/")
MCP_CRM_URL = os.getenv("MCP_CRM_URL", "").rstrip("/")
USE_METADATA_ID_TOKEN = os.getenv("USE_METADATA_ID_TOKEN", "true").lower() == "true"


class TicketRequest(BaseModel):
    ticket_id: str = Field(..., min_length=1, max_length=64)
    account_domain: str = Field(..., min_length=3, max_length=120)
    message: str = Field(..., min_length=1, max_length=4000)
    approved: bool = False
    approval_id: str | None = None


def log_event(severity: str, event: str, **fields: object) -> None:
    payload = {
        "severity": severity,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": "runtime-agent-sample",
        "agent_id": AGENT_ID,
        "owner": OWNER,
        "event": event,
        **fields,
    }
    logger.info(json.dumps(payload))


async def get_id_token(audience: str) -> str | None:
    if not USE_METADATA_ID_TOKEN:
        return None
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity",
            params={"audience": audience},
            headers={"Metadata-Flavor": "Google"},
        )
        resp.raise_for_status()
        return resp.text


def make_idempotency_key(ticket_id: str, account_domain: str, note: str) -> str:
    raw = f"{AGENT_ID}|{ticket_id}|{account_domain.lower()}|{note}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


async def post_with_auth(base_url: str, path: str, body: dict, correlation_id: str) -> dict:
    headers = {
        "X-Agent-Id": AGENT_ID,
        "X-Owner": OWNER,
        "X-Correlation-Id": correlation_id,
    }
    token = await get_id_token(base_url)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(f"{base_url}{path}", json=body, headers=headers)
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"Downstream call failed ({resp.status_code}): {resp.text}")
        return resp.json()


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "runtime-agent-sample",
        "agent_id": AGENT_ID,
        "owner": OWNER,
        "gateway_configured": bool(AI_GATEWAY_URL),
        "mcp_configured": bool(MCP_CRM_URL),
    }


@app.post("/agent/handle-ticket")
async def handle_ticket(req: TicketRequest) -> dict[str, object]:
    if not AI_GATEWAY_URL or not MCP_CRM_URL:
        raise HTTPException(status_code=500, detail="AI_GATEWAY_URL and MCP_CRM_URL must be configured.")

    corr_id = str(uuid.uuid4())

    # 1. Classify via central AI / Model Gateway (PII redacted there, cost attributed there)
    gateway_res = await post_with_auth(
        AI_GATEWAY_URL,
        "/v1/complete",
        {"prompt": req.message, "task": "classify_ticket"},
        corr_id,
    )

    # 2. Read-only lookup via Internal MCP Server
    lookup_res = await post_with_auth(
        MCP_CRM_URL,
        "/mcp/call",
        {"tool_name": "crm_search_contacts", "arguments": {"domain": req.account_domain}},
        corr_id,
    )

    proposed_note = f"Ticket {req.ticket_id}: {gateway_res['output']}"
    idem_key = make_idempotency_key(req.ticket_id, req.account_domain, proposed_note)

    # 3. HITL Gate — block side-effecting writes unless explicitly approved
    if not req.approved or not req.approval_id:
        log_event(
            "INFO",
            "hitl_approval_required",
            correlation_id=corr_id,
            ticket_id=req.ticket_id,
            account_domain=req.account_domain,
            idempotency_key=idem_key,
        )
        return {
            "status": "pending_human_approval",
            "correlation_id": corr_id,
            "ticket_id": req.ticket_id,
            "idempotency_key": idem_key,
            "classification": gateway_res,
            "crm_lookup": lookup_res,
            "proposed_write": {
                "tool_name": "crm_upsert_contact",
                "domain": req.account_domain,
                "note": proposed_note,
                "hint": "Re-send with approved=true and approval_id='HITL-123' to commit via the governed write path.",
            },
        }

    # 4. Approved write via Governed Connectivity (idempotent MCP write)
    write_res = await post_with_auth(
        MCP_CRM_URL,
        "/mcp/call",
        {
            "tool_name": "crm_upsert_contact",
            "arguments": {
                "domain": req.account_domain,
                "note": proposed_note,
                "idempotency_key": idem_key,
                "approval_id": req.approval_id,
            },
        },
        corr_id,
    )

    log_event(
        "INFO",
        "ticket_write_completed",
        correlation_id=corr_id,
        ticket_id=req.ticket_id,
        idempotency_key=idem_key,
        deduplicated=write_res.get("deduplicated", False),
    )

    return {
        "status": "completed",
        "correlation_id": corr_id,
        "ticket_id": req.ticket_id,
        "idempotency_key": idem_key,
        "classification": gateway_res,
        "crm_lookup": lookup_res,
        "crm_write": write_res,
    }
