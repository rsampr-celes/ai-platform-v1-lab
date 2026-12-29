# AI Platform v1 Lab (GCP)

Minimal, scale-to-zero implementation of the **Internal AI & Integration Platform v1** blueprint in `europe-north1` (Finland), using 5 least-privilege, keyless Non-Human Identity (NHI) service accounts.

## Architecture & Least-Privilege Matrix

| Service | Service Account | Can Access | Explicitly Denied |
|---|---|---|---|
| `ai-gateway` | `sa-ai-gateway` | `llm-provider-key-placeholder` (Secret Manager), Vertex AI (when enabled) | CRM secrets, public unauthenticated traffic |
| `mcp-crm-write` | `sa-conn-mcp-crm` | `crm-sandbox-api-key` (Secret Manager) | LLM keys, Vertex AI, public traffic |
| `runtime-agent-sample` | `sa-runtime-agent-sample` | `run.invoker` on `ai-gateway` & `mcp-crm-write` only | ALL Secret Manager secrets, Vertex AI, direct SaaS creds |
| `runtime-n8n` *(next phase)* | `sa-runtime-n8n` | `run.invoker` on `ai-gateway` & `mcp-crm-write` only | ALL Secret Manager secrets, Vertex AI, direct SaaS creds |
| *(registry / alerting)* | `sa-gov-registry` | `logging.viewer`, `monitoring.viewer` | Write access to any service or secret |

## Deploy from GCP Cloud Shell

1. Open [Cloud Shell](https://shell.cloud.google.com/?project=your-gcp-project-id).
2. Upload this folder (or zip it and upload via Cloud Shell menu → **Upload**).
3. Run:
   ```bash
   chmod +x deploy.sh verify.sh
   ./deploy.sh
   ./verify.sh
   ```

## What `verify.sh` Proves
1. **Service-to-service IAM auth:** All 3 services are private (`--no-allow-unauthenticated`) and talk via Google-signed ID tokens.
2. **PII redaction at the gateway:** Email/phone are stripped before reaching any LLM (`pii_redacted_count: 2`).
3. **HITL approval gate:** Writes stay blocked (`pending_human_approval`) until `approved=true` and `approval_id` are supplied.
4. **Idempotent governed write path:** Replaying `TKT-101` returns `deduplicated: true` instead of creating a duplicate CRM note.

## Optional: Switch `ai-gateway` to Live Vertex AI (Gemini)
```bash
gcloud projects add-iam-policy-binding <your-gcp-project-id> \
  --member="serviceAccount:sa-ai-gateway@<your-gcp-project-id>.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"

gcloud run services update ai-gateway \
  --region=europe-north1 \
  --update-env-vars="GATEWAY_MODE=vertex,VERTEX_LOCATION=europe-west1,DEFAULT_MODEL=gemini-2.0-flash-001"
```

## Cloud Logging Registry Query
```text
resource.type="cloud_run_revision"
jsonPayload.service=("ai-gateway" OR "mcp-crm-write" OR "runtime-agent-sample")
```
