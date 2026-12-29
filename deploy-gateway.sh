#!/usr/bin/env bash
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-your-gcp-project-id}"
REGION="${REGION:-europe-north1}"
VERTEX_LOCATION="${VERTEX_LOCATION:-global}"
DEFAULT_MODEL="${DEFAULT_MODEL:-gemini-3.5-flash}"

SA_GATEWAY="sa-ai-gateway@${PROJECT_ID}.iam.gserviceaccount.com"
SA_AGENT="sa-runtime-agent-sample@${PROJECT_ID}.iam.gserviceaccount.com"
SA_N8N="sa-runtime-n8n@${PROJECT_ID}.iam.gserviceaccount.com"
SA_GOV="sa-gov-registry@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> Targeting project=${PROJECT_ID} region=${REGION} vertex=${VERTEX_LOCATION} model=${DEFAULT_MODEL}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> 1/4 Granting Vertex AI User role ONLY to sa-ai-gateway (keyless Workload Identity)"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_GATEWAY}" \
  --role="roles/aiplatform.user" >/dev/null

echo "==> 2/4 Creating ai-gateway placeholder secret & scoped secretAccessor (optional future provider keys)"
if ! gcloud secrets describe "llm-provider-key-placeholder" >/dev/null 2>&1; then
  printf "%s" "placeholder-not-used-in-vertex-mode-$(openssl rand -hex 8)" | gcloud secrets create "llm-provider-key-placeholder" \
    --replication-policy="automatic" \
    --data-file=-
else
  echo "    Secret llm-provider-key-placeholder already exists, keeping existing value."
fi

gcloud secrets add-iam-policy-binding "llm-provider-key-placeholder" \
  --member="serviceAccount:${SA_GATEWAY}" \
  --role="roles/secretmanager.secretAccessor" >/dev/null

echo "==> 3/4 Deploying ONLY ai-gateway (private, min-instances=0, GATEWAY_MODE=vertex)"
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
  --set-env-vars="GATEWAY_MODE=vertex,GCP_PROJECT_ID=${PROJECT_ID},VERTEX_LOCATION=${VERTEX_LOCATION},DEFAULT_MODEL=${DEFAULT_MODEL},MAX_PROMPT_CHARS=4000,MAX_OUTPUT_TOKENS=256" \
  --set-secrets="LLM_PROVIDER_KEY=llm-provider-key-placeholder:latest" \
  --labels="plane=ai-gateway,owner=internal-it,env=sandbox"

GATEWAY_URL="$(gcloud run services describe ai-gateway --region="${REGION}" --format='value(status.url)')"

echo "==> 4/4 Binding service-level roles/run.invoker + read-only logging metric"
for caller in "${SA_AGENT}" "${SA_N8N}"; do
  gcloud run services add-iam-policy-binding ai-gateway \
    --region="${REGION}" \
    --member="serviceAccount:${caller}" \
    --role="roles/run.invoker" >/dev/null
done

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_GOV}" \
  --role="roles/logging.viewer" >/dev/null

if ! gcloud logging metrics describe ai_platform_error_count >/dev/null 2>&1; then
  gcloud logging metrics create ai_platform_error_count \
    --description="Errors across Internal AI Platform v1 Cloud Run services" \
    --log-filter='resource.type="cloud_run_revision" AND resource.labels.service_name="ai-gateway" AND severity>=ERROR'
fi

echo ""
echo "AI GATEWAY DEPLOYED (GATEWAY_MODE=vertex, min-instances=0)!"
echo "  URL: ${GATEWAY_URL}"
echo ""
echo "Next: run ./verify-gateway.sh"
