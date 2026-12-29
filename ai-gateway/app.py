"""AI / Model Gateway (v1 Lab)

Runs as: sa-ai-gateway@<your-gcp-project-id>.iam.gserviceaccount.com
Responsibilities:
- Only component allowed to hold LLM provider keys (from Secret Manager) or call Vertex AI.
- Redacts PII (emails, phone numbers) before sending prompts to any model.
- Enforces prompt-size cap, maxOutputTokens cap, and approved model allowlist.
- Emits structured JSON audit & cost attribution logs to Cloud Logging.
- Supports GATEWAY_MODE=mock (EUR 0 default) or GATEWAY_MODE=vertex (keyless Workload Identity).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("ai-gateway")

app = FastAPI(title="AI / Model Gateway (v1 Lab)", version="1.1.0")

GATEWAY_MODE = os.getenv("GATEWAY_MODE", "mock").lower()
DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "gemini-3.5-flash")
GCP_PROJECT_ID = os.getenv("GCP_PROJECT_ID", "your-gcp-project-id")
VERTEX_LOCATION = os.getenv("VERTEX_LOCATION", "europe-west1")
HAS_PROVIDER_KEY = bool(os.getenv("LLM_PROVIDER_KEY"))
MAX_PROMPT_CHARS = int(os.getenv("MAX_PROMPT_CHARS", "4000"))
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "256"))

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\w)\+?\d[\d\s\-()]{7,}\d\b")

# Approximate EUR rates per 1k tokens for attribution logging (check Vertex pricing for exact billing)
ALLOWED_MODELS = {
    "gemini-3.5-flash": {"input_eur_per_1k": 0.00015, "output_eur_per_1k": 0.0006},
    "gemini-3.5-flash-lite": {"input_eur_per_1k": 0.00008, "output_eur_per_1k": 0.0003},
    "gemini-2.5-flash": {"input_eur_per_1k": 0.00015, "output_eur_per_1k": 0.0006},
    "mock-classifier-v1": {"input_eur_per_1k": 0.0, "output_eur_per_1k": 0.0},
}

CLASSIFY_SYSTEM_INSTRUCTION = (
    "You are a support ticket classifier. Return strict JSON with keys: "
    "category (billing|identity_access|general_support), "
    "priority (low|medium|high), "
    "summary (short, preserving [REDACTED_*] tokens), "
    "recommended_action (short string noting HITL required before CRM writes)."
)


class CompleteRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=8000)
    task: Literal["classify_ticket", "summarize", "general"] = "general"
    model: str | None = None


def log_event(severity: str, event: str, **fields: object) -> None:
    payload = {
        "severity": severity,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": "ai-gateway",
        "event": event,
        **fields,
    }
    logger.info(json.dumps(payload))


def redact_pii(text: str) -> tuple[str, int]:
    count = 0

    def _sub_email(_match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return "[REDACTED_EMAIL]"

    def _sub_phone(_match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return "[REDACTED_PHONE]"

    redacted = EMAIL_RE.sub(_sub_email, text)
    redacted = PHONE_RE.sub(_sub_phone, redacted)
    return redacted, count


def vertex_endpoint(model: str) -> str:
    host = "aiplatform.googleapis.com" if VERTEX_LOCATION == "global" else f"{VERTEX_LOCATION}-aiplatform.googleapis.com"
    return (
        f"https://{host}/v1/projects/{GCP_PROJECT_ID}/"
        f"locations/{VERTEX_LOCATION}/publishers/google/models/{model}:generateContent"
    )


async def call_vertex_ai(model: str, task: str, prompt: str) -> tuple[str, int, int]:
    """Calls Vertex AI Gemini using Cloud Run Workload Identity (zero static keys)."""
    body: dict[str, object] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS},
    }
    if task == "classify_ticket":
        body["systemInstruction"] = {"parts": [{"text": CLASSIFY_SYSTEM_INSTRUCTION}]}
        body["generationConfig"]["responseMimeType"] = "application/json"  # type: ignore[index]

    async with httpx.AsyncClient(timeout=25.0) as client:
        tok_resp = await client.get(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
        )
        tok_resp.raise_for_status()
        access_token = tok_resp.json()["access_token"]

        resp = await client.post(
            vertex_endpoint(model),
            headers={"Authorization": f"Bearer {access_token}"},
            json=body,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Vertex HTTP {resp.status_code}: {resp.text[:500]}")
        data = resp.json()

    text = data["candidates"][0]["content"]["parts"][0]["text"]
    usage = data.get("usageMetadata", {})
    return text, int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0))


def run_mock_model(task: str, sanitized_prompt: str) -> tuple[str, int, int]:
    low = sanitized_prompt.lower()
    if task == "classify_ticket":
        if any(w in low for w in ("invoice", "billing", "refund", "payment")):
            category, priority = "billing", "high"
        elif any(w in low for w in ("login", "sso", "oauth", "access", "password")):
            category, priority = "identity_access", "high"
        else:
            category, priority = "general_support", "medium"
        output = json.dumps(
            {
                "category": category,
                "priority": priority,
                "summary": sanitized_prompt[:140],
                "recommended_action": "Propose CRM contact note update (HITL required before write)",
            }
        )
    else:
        output = f"[mock-gateway] Processed {task}: {sanitized_prompt[:180]}"

    prompt_tokens = max(1, len(sanitized_prompt) // 4)
    output_tokens = max(1, len(output) // 4)
    return output, prompt_tokens, output_tokens


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "ai-gateway",
        "mode": GATEWAY_MODE,
        "default_model": DEFAULT_MODEL if GATEWAY_MODE == "vertex" else "mock-classifier-v1",
        "max_prompt_chars": MAX_PROMPT_CHARS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "provider_key_loaded_from_secret": HAS_PROVIDER_KEY,
        "vertex_location": VERTEX_LOCATION,
    }


@app.post("/v1/complete")
async def complete(
    req: CompleteRequest,
    x_agent_id: str = Header(..., alias="X-Agent-Id"),
    x_owner: str = Header(..., alias="X-Owner"),
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-Id"),
) -> dict[str, object]:
    corr_id = x_correlation_id or str(uuid.uuid4())
    started = time.perf_counter()

    if len(req.prompt) > MAX_PROMPT_CHARS:
        log_event(
            "WARNING",
            "guardrail_blocked_prompt_too_large",
            agent_id=x_agent_id,
            owner=x_owner,
            correlation_id=corr_id,
            prompt_chars=len(req.prompt),
            max_chars=MAX_PROMPT_CHARS,
        )
        raise HTTPException(status_code=400, detail=f"Prompt exceeds guardrail limit ({MAX_PROMPT_CHARS} chars).")

    selected_model = req.model or (DEFAULT_MODEL if GATEWAY_MODE == "vertex" else "mock-classifier-v1")
    if selected_model not in ALLOWED_MODELS:
        log_event(
            "WARNING",
            "guardrail_blocked_disallowed_model",
            agent_id=x_agent_id,
            owner=x_owner,
            correlation_id=corr_id,
            requested_model=selected_model,
        )
        raise HTTPException(status_code=403, detail=f"Model '{selected_model}' is not on the approved gateway allowlist.")

    sanitized_prompt, pii_count = redact_pii(req.prompt)

    try:
        if GATEWAY_MODE == "vertex" and selected_model != "mock-classifier-v1":
            output, in_tok, out_tok = await call_vertex_ai(selected_model, req.task, sanitized_prompt)
            provider = "vertex-ai"
        else:
            output, in_tok, out_tok = run_mock_model(req.task, sanitized_prompt)
            provider = "mock"
    except Exception as exc:
        log_event(
            "ERROR",
            "model_call_failed",
            agent_id=x_agent_id,
            owner=x_owner,
            correlation_id=corr_id,
            model=selected_model,
            vertex_location=VERTEX_LOCATION,
            error=str(exc),
        )
        raise HTTPException(
            status_code=502,
            detail=f"Upstream model call failed. Check Cloud Logging for correlation_id={corr_id}.",
        ) from exc

    rates = ALLOWED_MODELS[selected_model]
    est_cost_eur = round((in_tok / 1000) * rates["input_eur_per_1k"] + (out_tok / 1000) * rates["output_eur_per_1k"], 6)
    latency_ms = round((time.perf_counter() - started) * 1000, 1)

    log_event(
        "INFO",
        "llm_completion",
        agent_id=x_agent_id,
        owner=x_owner,
        correlation_id=corr_id,
        provider=provider,
        model=selected_model,
        task=req.task,
        pii_redacted_count=pii_count,
        input_tokens=in_tok,
        output_tokens=out_tok,
        estimated_cost_eur=est_cost_eur,
        latency_ms=latency_ms,
    )

    return {
        "correlation_id": corr_id,
        "provider": provider,
        "model": selected_model,
        "pii_redacted_count": pii_count,
        "usage": {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "estimated_cost_eur": est_cost_eur,
        },
        "latency_ms": latency_ms,
        "output": output,
    }
