#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-your-gcp-project-id}"
REGION="${REGION:-europe-north1}"

GATEWAY_URL="$(gcloud run services describe ai-gateway --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)')"
ID_TOKEN="$(gcloud auth print-identity-token)"

echo "==> 1. Health check (${GATEWAY_URL}/health)"
curl -sf -H "Authorization: Bearer ${ID_TOKEN}" "${GATEWAY_URL}/health" | python3 -m json.tool

echo ""
echo "==> 2. Live Vertex AI call with PII redaction"
curl -sS -w "\nHTTP_STATUS:%{http_code}\n" -X POST "${GATEWAY_URL}/v1/complete" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "X-Agent-Id: sample-support-agent" \
  -H "X-Owner: internal-it" \
  -H "X-Correlation-Id: cloud-verify-001" \
  -d '{
    "prompt": "Urgent billing invoice question from alice@acme.example, phone +358 40 123 4567.",
    "task": "classify_ticket"
  }'

echo ""
echo "==> 3. Guardrail check: unapproved model (expect 403)"
curl -sS -w "\nHTTP_STATUS:%{http_code}\n" -X POST "${GATEWAY_URL}/v1/complete" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "X-Agent-Id: sample-support-agent" \
  -H "X-Owner: internal-it" \
  -H "X-Correlation-Id: cloud-verify-002" \
  -d '{
    "prompt": "Hello",
    "task": "general",
    "model": "gpt-unapproved"
  }'
