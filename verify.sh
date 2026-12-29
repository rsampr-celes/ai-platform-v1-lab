#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-your-gcp-project-id}"
REGION="${REGION:-europe-north1}"

AGENT_URL="$(gcloud run services describe runtime-agent-sample --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)')"
ID_TOKEN="$(gcloud auth print-identity-token)"

echo "==> 1. Health check"
curl -sf -H "Authorization: Bearer ${ID_TOKEN}" "${AGENT_URL}/health" | python3 -m json.tool

echo ""
echo "==> 2. Ticket with PII + approved=false (expect PII redacted + pending_human_approval)"
curl -sf -X POST "${AGENT_URL}/agent/handle-ticket" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "ticket_id": "TKT-101",
    "account_domain": "acme.example",
    "message": "Urgent billing invoice question from alice@acme.example, phone +358 40 123 4567.",
    "approved": false
  }' | python3 -m json.tool

echo ""
echo "==> 3. Same ticket with approved=true + approval_id=HITL-001 (expect deduplicated=false)"
curl -sf -X POST "${AGENT_URL}/agent/handle-ticket" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "ticket_id": "TKT-101",
    "account_domain": "acme.example",
    "message": "Urgent billing invoice question from alice@acme.example, phone +358 40 123 4567.",
    "approved": true,
    "approval_id": "HITL-001"
  }' | python3 -m json.tool

echo ""
echo "==> 4. Replay same approved write (expect deduplicated=true!)"
curl -sf -X POST "${AGENT_URL}/agent/handle-ticket" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "ticket_id": "TKT-101",
    "account_domain": "acme.example",
    "message": "Urgent billing invoice question from alice@acme.example, phone +358 40 123 4567.",
    "approved": true,
    "approval_id": "HITL-001"
  }' | python3 -m json.tool
