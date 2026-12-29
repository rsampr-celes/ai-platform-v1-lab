# AI Platform v1 Lab (GCP)

Minimal, scale-to-zero reference implementation of an **Internal AI & Integration Platform** on Google Cloud Run (`europe-north1`, Finland), demonstrating least-privilege keyless Non-Human Identity (NHI), a governed AI gateway, human-in-the-loop (HITL) approval gates, and idempotent writes.

## Architecture

```mermaid
flowchart LR
    subgraph RUNTIMES["Agent Runtimes (zero LLM / CRM secrets)"]
        AGENT["runtime-agent-sample<br/>sa-runtime-agent-sample"]
        N8N["runtime-n8n (planned)<br/>sa-runtime-n8n"]
    end

    subgraph GATEWAY["Governed AI Plane"]
        GW["ai-gateway<br/>sa-ai-gateway<br/>PII redaction · model allowlist<br/>owner header · prompt cap"]
        LLM["Vertex AI (Gemini)<br/>or mock mode"]
        S_LLM[("Secret Manager<br/>llm-provider-key-placeholder")]
    end

    subgraph CONN["Governed Connectivity Plane"]
        MCP["mcp-crm-write<br/>sa-conn-mcp-crm<br/>HITL gate · idempotency"]
        S_CRM[("Secret Manager<br/>crm-sandbox-api-key")]
    end

    subgraph GOV["Governance Plane"]
        REG["registry/agents.json<br/>+ Cloud Logging<br/>sa-gov-registry (read-only)"]
    end

    AGENT -->|"IAM ID token"| GW
    AGENT -->|"IAM ID token"| MCP
    N8N -.->|"IAM ID token"| GW
    N8N -.->|"IAM ID token"| MCP
    GW --> LLM
    GW -.->|"secretAccessor"| S_LLM
    MCP -.->|"secretAccessor"| S_CRM
    GW -.->|"JSON audit logs"| REG
    MCP -.->|"JSON audit logs"| REG
    AGENT -.->|"JSON audit logs"| REG
```

The editable source diagram is also included in [agent-workflow.drawio](agent-workflow.drawio).

## Least-Privilege Identity Matrix

| Service | Service Account | Can Access | Explicitly Denied |
|---|---|---|---|
| `ai-gateway` | `sa-ai-gateway` | `llm-provider-key-placeholder` (Secret Manager), Vertex AI (when enabled) | CRM secrets, public unauthenticated traffic |
| `mcp-crm-write` | `sa-conn-mcp-crm` | `crm-sandbox-api-key` (Secret Manager) | LLM keys, Vertex AI, public traffic |
| `runtime-agent-sample` | `sa-runtime-agent-sample` | `run.invoker` on `ai-gateway` & `mcp-crm-write` only | ALL Secret Manager secrets, Vertex AI, direct SaaS creds |
| `runtime-n8n` *(next phase)* | `sa-runtime-n8n` | `run.invoker` on `ai-gateway` & `mcp-crm-write` only | ALL Secret Manager secrets, Vertex AI, direct SaaS creds |
| *(registry / alerting)* | `sa-gov-registry` | `logging.viewer`, `monitoring.viewer` | Write access to any service or secret |

## Run Locally with Docker Compose

Run just the AI gateway in mock mode (zero cost, no GCP credentials required):

```bash
docker compose up --build
```

- `ai-gateway`: `http://127.0.0.1:8091`

Run the full 3-service stack (`ai-gateway`, `mcp-crm-write`, and `runtime-agent-sample`):

```bash
docker compose --profile full up --build
```

- `ai-gateway`: `http://127.0.0.1:8091`
- `mcp-crm-write`: `http://127.0.0.1:8092`
- `runtime-agent-sample`: `http://127.0.0.1:8093`

## Test with Postman

Import [postman/ai-gateway-v1-lab.postman_collection.json](postman/ai-gateway-v1-lab.postman_collection.json) (or open the local collection under `postman/collections/ai-gateway-v1-lab/`) to verify:

1. **Health Check** (`200`)
2. **Classify Ticket — PII Redaction** (`email` and phone stripped before model call)
3. **Blocked Unapproved Model** (`403`)
4. **Missing Owner Header** (`422`)
5. **Prompt Too Large** (`400`)
6. **Live Vertex AI — Gemini 3.5 Flash Lite (Cloud Run)** *(set `cloud_base_url` and `gcp_id_token` variables when testing against Cloud Run)*

## Deploy to GCP Cloud Run

Open [Cloud Shell](https://shell.cloud.google.com/?project=your-gcp-project-id), upload or clone this repository, and pass your GCP project ID via `PROJECT_ID`.

### Full 3-service lab (mock mode default)

```bash
chmod +x deploy.sh verify.sh
PROJECT_ID=your-gcp-project-id ./deploy.sh
PROJECT_ID=your-gcp-project-id ./verify.sh
```

### AI gateway only (live Vertex AI mode)

```bash
chmod +x deploy-gateway.sh verify-gateway.sh
PROJECT_ID=your-gcp-project-id ./deploy-gateway.sh
PROJECT_ID=your-gcp-project-id ./verify-gateway.sh
```

### Approved Model Allowlist (`ai-gateway/app.py`)

- `gemini-3.5-flash` *(default)*
- `gemini-3.5-flash-lite`
- `gemini-2.5-flash`
- `mock-classifier-v1`

### Switch an existing `ai-gateway` deployment to Vertex AI

```bash
gcloud projects add-iam-policy-binding <your-gcp-project-id> \
  --member="serviceAccount:sa-ai-gateway@<your-gcp-project-id>.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"

gcloud run services update ai-gateway \
  --region=europe-north1 \
  --update-env-vars="GATEWAY_MODE=vertex,VERTEX_LOCATION=global,DEFAULT_MODEL=gemini-3.5-flash"
```

## What `verify.sh` Proves

1. **Service-to-service IAM auth:** All 3 services are private (`--no-allow-unauthenticated`) and communicate using Google-signed ID tokens.
2. **PII redaction at the gateway:** Email and phone numbers are stripped before reaching any LLM (`pii_redacted_count: 2`).
3. **HITL approval gate:** Writes stay blocked (`pending_human_approval`) until `approved=true` and `approval_id` are supplied.
4. **Idempotent governed write path:** Replaying `TKT-101` returns `deduplicated: true` instead of creating a duplicate CRM note.

## Cloud Logging Registry Query

```text
resource.type="cloud_run_revision"
jsonPayload.service=("ai-gateway" OR "mcp-crm-write" OR "runtime-agent-sample")
```

## License

Released under the [MIT License](LICENSE).
