#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-your-gcp-project-id}"
REGION="${REGION:-europe-north1}"
VERTEX_LOCATION="${VERTEX_LOCATION:-europe-west1}"

SA_GATEWAY="sa-ai-gateway@${PROJECT_ID}.iam.gserviceaccount.com"
SA_MCP="sa-conn-mcp-crm@${PROJECT_ID}.iam.gserviceaccount.com"
SA_AGENT="sa-runtime-agent-sample@${PROJECT_ID}.iam.gserviceaccount.com"
SA_N8N="sa-runtime-n8n@${PROJECT_ID}.iam.gserviceaccount.com"
SA_GOV="sa-gov-registry@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> Targeting project=${PROJECT_ID} region=${REGION}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> 1/5 Creating scoped Secret Manager secrets (placeholders, zero real keys)"
create_secret_if_missing() {
  local name="$1"
  local value="$2"
  if ! gcloud secrets describe "${name}" >/dev/null 2>&1; then
    printf "%s" "${value}" | gcloud secrets create "${name}" \
      --replication-policy="automatic" \
      --data-file=-
  else
    echo "    Secret ${name} already exists, keeping existing value."
  fi
}

create_secret_if_missing "llm-provider-key-placeholder" "placeholder-replace-with-real-key-$(openssl rand -hex 8)"
create_secret_if_missing "crm-sandbox-api-key" "sandbox-crm-token-$(openssl rand -hex 8)"

echo "==> 2/5 Binding SECRET-LEVEL least-privilege access (no project-wide grants!)"
gcloud secrets add-iam-policy-binding "llm-provider-key-placeholder" \
  --member="serviceAccount:${SA_GATEWAY}" \
  --role="roles/secretmanager.secretAccessor" >/dev/null

gcloud secrets add-iam-policy-binding "crm-sandbox-api-key" \
  --member="serviceAccount:${SA_MCP}" \
  --role="roles/secretmanager.secretAccessor" >/dev/null

echo "==> 3/5 Deploying ai-gateway (private, scale-to-zero, sa-ai-gateway)"
gcloud run deploy ai-gateway \
  --source="./ai-gateway" \
  --region="${REGION}" \
  --platform=managed \
  --service-account="${SA_GATEWAY}" \
  --no-allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --cpu=1 \
  --memory=256Mi \
  --set-env-vars="GATEWAY_MODE=mock,GCP_PROJECT_ID=${PROJECT_ID},VERTEX_LOCATION=${VERTEX_LOCATION}" \
  --set-secrets="LLM_PROVIDER_KEY=llm-provider-key-placeholder:latest" \
  --labels="plane=ai-gateway,owner=internal-it,env=sandbox"

GATEWAY_URL="$(gcloud run services describe ai-gateway --region="${REGION}" --format='value(status.url)')"

echo "==> 4/5 Deploying mcp-crm-write (private, scale-to-zero, sa-conn-mcp-crm)"
gcloud run deploy mcp-crm-write \
  --source="./mcp-crm-write" \
  --region="${REGION}" \
  --platform=managed \
  --service-account="${SA_MCP}" \
  --no-allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --cpu=1 \
  --memory=256Mi \
  --set-secrets="CRM_API_KEY=crm-sandbox-api-key:latest" \
  --labels="plane=governed-connectivity,owner=internal-it,env=sandbox"

MCP_URL="$(gcloud run services describe mcp-crm-write --region="${REGION}" --format='value(status.url)')"

echo "==> 5/5 Deploying runtime-agent-sample (private, scale-to-zero, sa-runtime-agent-sample)"
gcloud run deploy runtime-agent-sample \
  --source="./runtime-agent-sample" \
  --region="${REGION}" \
  --platform=managed \
  --service-account="${SA_AGENT}" \
  --no-allow-unauthenticated \
  --min-instances=0 \
  --max-instances=2 \
  --cpu=1 \
  --memory=256Mi \
  --set-env-vars="AGENT_ID=sample-support-agent,OWNER=internal-it,AI_GATEWAY_URL=${GATEWAY_URL},MCP_CRM_URL=${MCP_URL}" \
  --labels="plane=agent-runtime,owner=internal-it,env=sandbox"

AGENT_URL="$(gcloud run services describe runtime-agent-sample --region="${REGION}" --format='value(status.url)')"

echo "==> Binding SERVICE-LEVEL roles/run.invoker (only approved runtime identities)"
for svc in ai-gateway mcp-crm-write; do
  for caller in "${SA_AGENT}" "${SA_N8N}"; do
    gcloud run services add-iam-policy-binding "${svc}" \
      --region="${REGION}" \
      --member="serviceAccount:${caller}" \
      --role="roles/run.invoker" >/dev/null
  done
done

echo "==> Binding minimal governance roles to sa-gov-registry (read-only)"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_GOV}" \
  --role="roles/logging.viewer" >/dev/null
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_GOV}" \
  --role="roles/monitoring.viewer" >/dev/null

echo "==> Creating Cloud Logging error metric (ai_platform_error_count)"
if ! gcloud logging metrics describe ai_platform_error_count >/dev/null 2>&1; then
  gcloud logging metrics create ai_platform_error_count \
    --description="Errors across Internal AI Platform v1 Cloud Run services" \
    --log-filter='resource.type="cloud_run_revision" AND (resource.labels.service_name="ai-gateway" OR resource.labels.service_name="mcp-crm-write" OR resource.labels.service_name="runtime-agent-sample") AND severity>=ERROR'
fi

echo ""
echo "DEPLOY COMPLETE!"
echo "  ai-gateway:           ${GATEWAY_URL}"
echo "  mcp-crm-write:        ${MCP_URL}"
echo "  runtime-agent-sample: ${AGENT_URL}"
echo ""
echo "Run ./verify.sh to test PII redaction, HITL blocking, approved write, and idempotency dedup."
