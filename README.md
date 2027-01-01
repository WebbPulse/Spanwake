# Spanwake

Spanwake is a hosted service for storing and searching application logs and traces. Apps send OpenTelemetry data over OTLP/HTTP, or point an existing Sentry SDK at it, and developers search the results in a web console.

- Log search, trace search and a trace waterfall view
- Projects, each with its own ingest keys
- Errors grouped by fingerprint, available through the API but not yet in the console
- Retention of 30, 90 or 365 days

It runs serverless on AWS. Lambda receives telemetry, Firehose writes it to S3, Athena queries it, and DynamoDB holds accounts and settings.

## Status

Spanwake is in early development and **not ready for outside users**.

- The site is up at [spanwake.dev](https://spanwake.dev) and the API at `https://api.spanwake.dev`, but signed-in console routes are turned off in production (`identity_jwt_enabled = false` in `infra/env/production.tfvars`) and refuse every request.
- **Metrics are not supported.** Only logs and traces are accepted. Sentry items other than events, transactions, spans, logs and client reports are accepted and dropped.
- **Alert rules can be saved but nothing evaluates them**, so no alert fires.
- **Trace explanations** exist in the code but are turned off in every environment.
- The staging environment is behind an access gate and is not public.

## Layout

| Path | What it is |
|---|---|
| `backend/` | FastAPI on Lambda through the Lambda Web Adapter, plus the compaction function. `e2e/` holds the end-to-end suite. |
| `frontend/` | The console, React and Vite |
| `infra/` | Terraform for the staging and production environments |

Ingest endpoints:

| Endpoint | Accepts |
|---|---|
| `POST /v1/logs` | OTLP/HTTP logs |
| `POST /v1/traces` | OTLP/HTTP traces |
| `POST /api/<project_id>/envelope/` | Sentry envelopes |

## Run locally

You need Python 3.13, uv, Node 22 or newer, pnpm and Docker. You also need read access to WebbPulse's private CodeArtifact packages (`webbpulse` and `@webbpulse/*`); `CLAUDE.md` has the sign-in steps.

Start the API on port 8000:

```sh
cd backend
docker compose up -d
UV_INDEX_CODEARTIFACT_USERNAME=aws uv sync --frozen
export DYNAMODB_ENDPOINT_URL=http://localhost:8001
export AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AWS_DEFAULT_REGION=us-west-2
uv run python scripts/create_local_tables.py
uv run uvicorn app.main:app --reload
```

Start the console on port 5173:

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm dev
```

A local run has no telemetry store: ingested rows stay in memory and every query answers 503.

## Test

```sh
cd backend && uv run pytest
cd frontend && pnpm test:run && pnpm lint && pnpm typecheck && pnpm format:check
```

CI also lints the Terraform and runs an end-to-end suite against a local stack.

## Delivery

Pull requests target `staging` and must pass `all-checks-passed`. Merges to `staging` deploy to the staging account and run `e2e (staging)`; a `staging` to `main` release PR deploys production. The Terraform workspaces apply on merge.
