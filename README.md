# Méliès — Paris Cinema Concierge Multi-Agent System

> **Track:** Concierge Agents — *AI in 5 Days Assessment Agent*  
> **Named in honor of:** Georges Méliès, French cinema pioneer  
> **Stack:** Python 3.12 · `uv` · Google ADK (`google-adk`) · Gemini (3-tier routing) · FastAPI · Zero-Build Web UI (Google Maps / Leaflet) · Textual + Rich TUI · SQLite (FTS5) / Firestore · OpenTelemetry · Terraform · Cloud Run

---

## 1. Problem & Solution

Planning a great night at the movies in Paris is surprisingly fragmented:
- **Cinema history & filmography** live in databases like TMDB and editorial sources (directors, actors, genres, movements like *la Nouvelle Vague*, Italian Neorealism, or Spaghetti Westerns).
- **The Paris cinema scene** spans over 40 iconic venues—from *La Cinémathèque française* and *Forum des Images* to Left Bank *Art et Essai* institutions (*Le Champo*, *Reflet Médicis*, *Christine Cinéma Club*, *Le Louxor*) and major multiplexes (*UGC*, *MK2*, *Pathé*)—each with different `VOSTFR`/`VF` policies, 35mm/70mm/IMAX formats, festivals, avant-premières, and **four incompatible fidelity passes** (*UGC Illimité*, *Pathé CinéPass*, *Carte CIP*, *Cinémathèque Libre Pass*).
- **Parisian geography & transit** require balancing arrondissements (`1er–20e`), metro transfers, walking times, and tight buffers for double features.

**Méliès** solves this with a production-grade, bilingual (**EN/FR**) multi-agent concierge built on **Google Agent Development Kit (ADK)** and **Gemini**. It combines specialized agents, strict Pydantic v2 tool contracts, persistent SQLite/Firestore memory, deterministic PII redaction, Human-in-the-Loop confirmation stops, OpenTelemetry observability, and dual interfaces (a Graphical Web UI with interactive Paris maps and a Textual + Rich terminal UI) deployable locally or on Google Cloud Run.

---

## 2. System Architecture

```mermaid
flowchart TD
    subgraph Clients
        Web["Graphical Web UI<br/>(Chat + Google Maps / Leaflet + Preferences + HITL Modal)"]
        TUI["Textual + Rich TUI<br/>(Chatbot + HITL Modal, HTTP/SSE or --local)"]
        ADKCLI["ADK CLI<br/>(adk web / adk run / adk eval)"]
    end

    subgraph Runtime["Unified FastAPI + ADK Runner (Local or Cloud Run)"]
        API["FastAPI Server<br/>(SSE Chat, /confirm HITL, Profiles, .ics, Rate Limit)"]
        App["ADK App<br/>(EventsCompactionConfig + ResumabilityConfig + Plugins)"]
        Coord["melies_coordinator<br/>(Gemini Pro Tier)"]

        subgraph Specialists["Domain Specialists (Gemini Flash Tier)"]
            Hist["movie_history_agent<br/>(TMDB + Wikipedia + Movements)"]
            Scene["paris_scene_agent<br/>(Paris KB + Pricing + Live Search AgentTool)"]
            Geo["paris_geography_agent<br/>(20 Arrondissements + Google Maps REST)"]
        end

        subgraph OutingPipeline["SequentialAgent: outing_planner_pipeline"]
            FanOut["ParallelAgent: outing_research_fanout<br/>(History || Scene || Geography)"]
            Synth["itinerary_synthesizer_agent<br/>(Gemini Pro Tier)"]
            Critic["grounding_critic_agent<br/>(Gemini Flash-Lite Tier)"]
            FanOut --> Synth --> Critic
        end

        AsyncMem["AsyncMemoryConsolidator<br/>(asyncio.Queue + Flash-Lite)"]
        PII["DeterministicPIIRedactor"]
    end

    subgraph Storage["Dual Persistence Backend"]
        SQLite["SQLite (Local: WAL + FTS5)"]
        Firestore["Firestore Native (Cloud Run)"]
    end

    subgraph Telemetry["Observability & Tracing"]
        Logs["structlog JSON<br/>(Paired agent.intent & agent.outcome)"]
        OTel["OpenTelemetry Spans<br/>(Cloud Trace / OTLP)"]
    end

    Web --> API
    TUI -->|HTTP/SSE or --local| API
    ADKCLI --> App
    API --> App --> Coord
    Coord --> Hist
    Coord --> Scene
    Coord --> Geo
    Coord --> OutingPipeline
    App -.->|post-turn non-blocking| AsyncMem
    AsyncMem --> PII --> Storage
    App --> PII --> Logs
    App --> OTel
    App --> Storage
```

### Strategic 3-Tier Gemini Model Routing
Model identifiers are driven centrally by `ModelRouter` (`src/melies/config/models.py`) and environment variables:
- **Pro Tier (`MELIES_MODEL_PRO`, default `gemini-pro-latest`):** `melies_coordinator`, `itinerary_synthesizer_agent`
- **Flash Tier (`MELIES_MODEL_FLASH`, default `gemini-flash-latest`):** `movie_history_agent`, `paris_scene_agent`, `paris_web_search_agent`, `paris_geography_agent`, and the 3 parallel research branches
- **Flash-Lite Tier (`MELIES_MODEL_LITE`, default `gemini-flash-lite-latest`):** `grounding_critic_agent`, ADK `LlmEventSummarizer` (history compaction), `AsyncMemoryConsolidator`, and guardrail self-evaluation

### Human-in-the-Loop (`ToolConfirmation`) Flow

```mermaid
sequenceDiagram
    participant U as User (Web UI / TUI)
    participant API as FastAPI SSE Runtime
    participant ADK as ADK Runner + Coordinator
    participant Tool as HITL Tool (Outing / Profile)
    participant DB as SQLite / Firestore

    U->>API: POST /api/v1/chat/stream
    API->>ADK: runner.run_async(user_id, session_id, message)
    ADK->>Tool: invoke tool (tool_confirmation is None)
    Tool->>ADK: tool_context.request_confirmation(hint, payload)
    ADK-->>API: Event(adk_request_confirmation)
    API-->>U: SSE event: confirmation_required
    U->>API: POST /api/v1/confirm {approved: true}
    API->>ADK: runner.run_async(FunctionResponse(ToolConfirmation))
    ADK->>Tool: resume with tool_confirmation.confirmed == True
    Tool->>DB: Save OutingRecord + .ics (or updated UserProfile)
    API-->>U: SSE event: outing_created + token + done
```

---

## 3. Quick Start (Local Development)

### Prerequisites
- [`uv`](https://docs.astral.sh/uv/) (manages Python 3.12 automatically via `.python-version`)
- Optional API keys for `hybrid`/`live` mode: `GEMINI_API_KEY`, `TMDB_API_KEY`, `GOOGLE_MAPS_API_KEY`, and optional browser-restricted `GOOGLE_MAPS_JS_API_KEY`

### Install & Configure
```bash
git clone <your-public-repo-url>
cd melies
uv sync --dev
cp .env.example .env
# Edit .env with your API keys (or run immediately in zero-key deterministic `fixture` mode!)
```

### Run Locally
1. **Graphical Web UI + FastAPI Server** (interactive Paris map, chat, preferences drawer, HITL modal, `.ics` export):
   ```bash
   # Zero-key deterministic demo mode (offline Paris catalog + fixtures + Leaflet map)
   uv run melies serve --mode fixture

   # Live/Hybrid mode with your .env API keys
   uv run melies serve --mode hybrid
   ```
   Open `http://127.0.0.1:8080` in your browser.

2. **Textual + Rich TUI**:
   ```bash
   # Connect to a running local or Cloud Run server over HTTP/SSE
   uv run melies tui --url http://127.0.0.1:8080 --user camille

   # Or run directly in-process with zero server setup
   uv run melies tui --local --mode fixture --user camille
   ```

3. **Inspect Version & Strategic Model Routing Table**:
   ```bash
   uv run melies version
   ```

---

## 4. Google ADK CLI Workflows

`src/melies/agent.py` exports both `app` (complete ADK `App` with compaction, resumability, observability, and guardrail plugins) and `root_agent` for direct ADK CLI discovery:

```bash
# 1. Launch ADK Developer Web UI discovering `src/melies/agent.py`
uv run adk web src

# 2. Run interactive CLI session via ADK CLI
uv run adk run src/melies

# 3. Run ADK Evaluation against the 10-scenario golden dataset (install eval extra first)
uv sync --dev --extra eval
uv run adk eval src/melies tests/evals/melies_golden.evalset.json \
  --config_file_path tests/evals/test_config.json

# 4. Direct Cloud Run deployment via ADK CLI (alternative to Terraform below)
uv run adk deploy cloud_run \
  --project=<PROJECT_ID> \
  --region=europe-west9 \
  --service_name=melies \
  src/melies
```

---

## 5. Testing, Quality Gates & Automated Evaluations

```bash
# Lint & format verification (includes ruff T201 banning raw print() in src/)
uv run ruff check .
uv run ruff format --check .

# Static type checking with ty
uv run ty check

# Full deterministic offline test suite (unit, integration, Web UI/SSE, Textual Pilot, golden evals)
MELIES_DATA_MODE=fixture uv run pytest -v --cov=melies --cov-report=term-missing

# Dedicated Melies evaluation harness
uv run melies eval          # Tier 1: deterministic offline golden suite (10 scenarios)
uv run melies eval --live   # Tier 2: live Gemini ADK AgentEvaluator (requires GEMINI_API_KEY)
```

---

## 6. Cloud Run Deployment with Terraform & Secret Manager

Modular IaC lives under `infra/terraform/` and provisions Artifact Registry, Firestore (Native Mode), Secret Manager secret shells, a least-privilege Cloud Run runtime service account, required GCP APIs, and Cloud Run v2.

### 1. Populate Secrets in Secret Manager (Zero Hardcoded Keys)
```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# Set project_id in terraform.tfvars

terraform init
terraform apply -target=google_project_service.required -target=google_secret_manager_secret.api_keys

# Add secret versions securely out-of-band (never committed to git or tfstate)
printf '%s' "$GEMINI_API_KEY" | gcloud secrets versions add melies-gemini-api-key --project=<PROJECT_ID> --data-file=-
printf '%s' "$TMDB_API_KEY" | gcloud secrets versions add melies-tmdb-api-key --project=<PROJECT_ID> --data-file=-
printf '%s' "$GOOGLE_MAPS_API_KEY" | gcloud secrets versions add melies-google-maps-api-key --project=<PROJECT_ID> --data-file=-
```

### 2. Build & Push Container Image, Then Apply Terraform
```bash
# Build and push to Artifact Registry (europe-west9 = Paris)
gcloud builds submit \
  --project=<PROJECT_ID> \
  --tag europe-west9-docker.pkg.dev/<PROJECT_ID>/melies/melies:latest \
  .

# Provision Cloud Run + Firestore + IAM + Secret mounts
cd infra/terraform
terraform apply
```

### 3. Accessing Cloud Run Securely
By default `allow_unauthenticated = false` (private IAM-authenticated access):
```bash
gcloud run services proxy melies --project=<PROJECT_ID> --region=europe-west9 --port=8080
# Web UI: http://127.0.0.1:8080
# TUI:    uv run melies tui --url http://127.0.0.1:8080
```
To intentionally expose a public demo URL (protected by FastAPI per-IP rate limiting and per-session token/turn budgets), set `allow_unauthenticated = true` in `terraform.tfvars` and re-apply.

---

## 7. AgentOps Code Review Matrix Mapping (95 / 95 Points)

| # | Category | Criterion | Pts | Implementation Evidence | Verification |
| :-: | :--- | :--- | :-: | :--- | :--- |
| 1 | Tool & Interface Design | Comprehensive Tool Docstrings | 5 | Google-style docstrings covering every arg & return on all 16 tools (`src/melies/tools/*.py`) | `tests/unit/test_tool_contracts.py` |
| 2 | Tool & Interface Design | Descriptive Naming | 5 | Specific `verb_noun` names (`find_paris_screenings`, `calculate_route_to_cinema`, etc.) | `tests/unit/test_tool_contracts.py` |
| 3 | Tool & Interface Design | Explicit JSON Schemas | 5 | Strict Pydantic v2 `extra="forbid"` input & typed output models (`src/melies/schemas/*.py`) | `tests/unit/test_tool_contracts.py` |
| 4 | Tool & Interface Design | Guided Error Handling | 5 | `ToolError` envelope with `error_code`, `retryable`, `recovery_instruction` | `tests/unit/test_guided_errors.py` |
| 5 | Context & Memory | Robust System Instructions | 5 | Bilingual EN/FR constitution (`src/melies/prompts/constitution.py`, `agents.py`) | `tests/unit/test_agent_topology.py` |
| 6 | Context & Memory | History Compaction | 5 | ADK `EventsCompactionConfig` + Flash-Lite `LlmEventSummarizer` (`src/melies/agents/app_factory.py`) | `tests/unit/test_compaction.py` |
| 7 | Context & Memory | Persistent Session State | 5 | `MeliesSessionService` on SQLite (WAL + FTS5) & Firestore (`src/melies/storage/*.py`) | `tests/integration/test_session_persistence.py` |
| 8 | Context & Memory | Async Memory Operations | 5 | Non-blocking `AsyncMemoryConsolidator` (`asyncio.Queue` worker in `src/melies/memory/consolidator.py`) | `tests/unit/test_async_memory.py` |
| 9 | Orchestration & Logic | Multi-Agent Patterns | 5 | Coordinator + 3 specialists + `ParallelAgent` fan-out + `SequentialAgent` Plan/Critic (`src/melies/agents/*.py`) | `tests/unit/test_agent_topology.py` |
| 10 | Orchestration & Logic | Strategic Model Routing | 5 | 3-tier configurable `ModelRouter` (Pro / Flash / Flash-Lite in `src/melies/config/models.py`) | `tests/unit/test_model_routing.py` |
| 11 | Orchestration & Logic | Guardrails & Policy Plugins | 5 | `MeliesGuardrailPlugin` (prompt-injection, budgets, URL allowlist, grounding critic, Model Armor hook) | `tests/unit/test_guardrails.py` |
| 12 | Orchestration & Logic | Human-in-the-Loop Hooks | 5 | ADK `tool_context.request_confirmation(...)` on outing finalization & sensitive profile edits/reset | `tests/integration/test_hitl_flow.py`, `test_tui.py` |
| 13 | Observability & Tracing | Structured JSON Logging | 5 | `structlog` JSON renderer + ruff `T20` banning `print()` (`src/melies/observability/logging.py`) | `tests/unit/test_observability.py` |
| 14 | Observability & Tracing | Intent vs. Outcome Capture | 5 | `ObservabilityPlugin` emitting paired `agent.intent` & `agent.outcome` JSON logs (`src/melies/plugins/observability.py`) | `tests/unit/test_intent_outcome.py` |
| 15 | Observability & Tracing | Distributed Tracing | 5 | OpenTelemetry spans across FastAPI, `httpx`, agents & tools (`src/melies/observability/tracing.py`) | `tests/unit/test_tracing.py`, `test_intent_outcome.py` |
| 16 | Observability & Tracing | PII Redaction | 5 | Local `DeterministicPIIRedactor` before logging & memory persistence (`src/melies/privacy/redactor.py`) | `tests/unit/test_pii_redactor.py` |
| 17 | Infrastructure & CI/CD | Automated Evaluation Suites | 5 | Two-tier `pytest` + ADK golden `tests/evals/melies_golden.evalset.json` + GitHub Actions | `tests/evals/test_eval_suite.py` |
| 18 | Infrastructure & CI/CD | Infrastructure as Code | 5 | Modular Terraform (`infra/terraform/*.tf`), `Dockerfile`, CI, and `adk` CLI docs above | `tests/unit/test_infra_configs.py`, `.github/workflows/ci.yml` |
| 19 | Infrastructure & CI/CD | Secure Secret Management | 5 | Secret Manager mounts (`infra/terraform/secrets.tf`, `src/melies/config/secrets.py`), zero hardcoded keys | `tests/unit/test_secrets.py`, `test_infra_configs.py` |

---

## 8. License

Licensed under the [Apache License 2.0](LICENSE). Full engineering design details live in [SPEC.md](SPEC.md).
