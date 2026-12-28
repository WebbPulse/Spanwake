# CLAUDE.md

Spanwake: hosted observability (traces, logs and metrics). A FastAPI Lambda,
one React/TypeScript console and Terraform, serverless only (Lambda,
DynamoDB, S3 and CloudFront; no EC2, VPC or NAT).

## Commands

### Console (`frontend/`)

```bash
pnpm install --frozen-lockfile  # Installs from pnpm-lock.yaml only
pnpm run dev                    # Vite dev server on 5173
pnpm run build                  # tsc -b + Vite build
pnpm run lint                   # ESLint (prettier/prettier runs as a rule)
pnpm run format:check           # Prettier check
pnpm run typecheck              # tsc -b
pnpm run test:run               # Vitest once; CI appends --coverage
```

pnpm is pinned by `packageManager`; run it through corepack, or
`npx pnpm@<version>` on a Node without corepack. `@webbpulse/*` packages
resolve from CodeArtifact through `.npmrc`: run
`aws codeartifact login --tool npm --domain webbpulse --domain-owner 432410731887 --repository npm --namespace @webbpulse --region us-west-2 --profile WebbPulse-Artifacts/AgentToolkit`
before installing.

### Backend (`backend/`)

```bash
uv sync --locked
docker compose up -d
export DYNAMODB_ENDPOINT_URL=http://localhost:8001
uv run python scripts/create_local_tables.py
uv run uvicorn app.main:app --reload       # every route
PORT=8013 uv run python -m app.lambda_api  # as deployed
```

`webbpulse` resolves from the CodeArtifact `codeartifact` uv index. uv
authenticates through the `keyrings.codeartifact` keyring backend, so no token
ever appears on a command line: `UV_INDEX_CODEARTIFACT_USERNAME=aws uv sync --frozen`.
The username is required; without it CodeArtifact answers 401. Never run
`aws codeartifact get-authorization-token` or `keyring get`.

### Infra (`infra/`)

```bash
terraform init -backend=false
terraform fmt -check -recursive
terraform validate
tflint
```

Regenerate `.terraform.lock.hcl` after a provider change with
`terraform providers lock -platform=linux_amd64 -platform=linux_arm64 -platform=darwin_arm64 -platform=darwin_amd64`.

## Standards

- **Targeted tests.** Backend (moto-backed, no AWS needed):
  `uv run pytest tests/test_x.py::test_name -o addopts=` (the `pytest.ini`
  addopts add coverage). Frontend: `pnpm run test:run src/App.test.tsx`.
- **Lint and format.** Backend: `uv run ruff check .`, `uv run ruff format --check .`,
  `uv run pyright`. Ruff selects `ALL`. Frontend: `pnpm run lint`,
  `pnpm run format:check`, `pnpm run typecheck`. ESLint is
  `recommendedTypeChecked` through `@webbpulse/eslint-config`.
- **Docstrings.** Python: Google style. TypeScript: TSDoc. Terraform: a
  `description` on every variable and output.
- **Typing.** Pyright `standard`. TypeScript `strict` and
  `noUncheckedIndexedAccess` through the `@webbpulse/tsconfig` preset.
- **Hash pinning.** `uv.lock`, `pnpm-lock.yaml` and
  `infra/.terraform.lock.hcl` are committed and installs are frozen
  (`uv sync --locked`, `pnpm install --frozen-lockfile`). Images are pinned by
  `@sha256`, third-party actions by commit SHA; org workflows stay on `@v3`.
  The `Dependency pins` CI job enforces it.
- **Shared packages first.** Tenant and org context in the console comes from
  `@webbpulse/tenancy` (`OrgProvider`), pinned exactly; do not write a local one.

## Architecture

### Console

- `frontend/`: today a shell rendering `[data-testid=page-console]`, which
  the deployed e2e journey checks. It builds with `VITE_API_BASE_URL` from the
  Environment's `API_BASE_URL`

### Backend

- **Runtime**: one FastAPI app served by the zip function `spanwake-<env>-api`
  through its `live` alias (Python 3.13, arm64, `module.api_lambda` from the
  platform `lambda-api` module). The Lambda Web Adapter layer execs `run.sh`,
  which runs `app.lambda_api`. Domains register in `app/wiring.py`
  (`webbpulse.composition`); `status` is the only one so far
- **Routes**: `GET /`, `GET /health` (describes the main table, 503 on
  failure). API Gateway uses explicit route keys and no `$default`
- **CORS is owned by API Gateway**: `module "api"` allows the console's
  CloudFront origin; the app reads the same list from `CORS_ALLOW_ORIGINS`
- **Database**: one single-table DynamoDB table, `spanwake-<env>-main`
  (string `PK`/`SK`, on-demand, TTL `expires_at`). Definition in `app/db.py`
- **Encryption**: one customer managed KMS key per environment,
  `alias/spanwake-<env>/tenant`, shared by every tenant. The main table is
  encrypted under it. The API role may use it through DynamoDB, or directly to
  wrap and unwrap tenant keys when the encryption context names
  `product=spanwake` and an `org_id`. Later telemetry
  storage reuses this key; do not create per-tenant keys
- **Config**: `ENVIRONMENT`, `DYNAMODB_TABLE_PREFIX`, `DYNAMODB_ENDPOINT_URL`,
  `CORS_ALLOW_ORIGINS`, `LOG_LEVEL`

## Deployment

Follows the global delivery pipeline. Repo-specific facts:

- Accounts: production `244525753875`, staging `004170646619`. The stack is in
  `us-west-2`, next to CodeArtifact and the Lambda artifact buckets.
- State lives on the WebbPulse Terraform control plane, workspaces
  `Spanwake-staging` and `Spanwake`, working directory `infra/`,
  declared in WebbPulse-Platform. There is no `cloud` or `backend` block: the
  workspaces are VCS-driven. Each workspace passes `env/<environment>.tfvars`;
  the plan fails if the run role resolves to a different account than
  `aws_account_id`.
- DNS: production owns the `spanwake.dev` apex zone, created by the Route 53
  Registrar and adopted by a production-only `import` block in `route53.tf`
  that looks the zone id up by name. Platform creates the
  `staging.spanwake.dev` delegation; staging declares
  `parent_route53_zone_id` for it.
- Terraform never ships application code: the API function is created from
  `lambda/spanwake-api/bootstrap.zip` in the account's
  `webbpulse-lambda-artifacts-<account>-us-west-2` bucket, and CI publishes.
- `deploy-backend.yml` builds the zip with the org `.github`
  `python-lambda-zip.yml@v3` when the Environment sets `LAMBDA_ARTIFACT_BUCKET`
  and `AWS_DEPLOY_ROLE_ARN`, then `lambda-api-deploy.yml@v3` publishes the
  version, moves `live` and smokes `GET /health`. Rollback is
  `update-alias live` to the previous version.
- The API and compaction functions ship separate zips. `spanwake-api` holds the
  project dependencies; `spanwake-compaction` holds only the `compaction`
  dependency group, the one place DuckDB is declared. A new import in
  `app/compaction_lambda.py`'s tree needs its package in that group. CI and
  the deploy fail either zip past 150 MiB unzipped.
- Terraform creates both functions from `lambda/spanwake-api/bootstrap.zip`.
  One seeded from today's API zip has no DuckDB, so in a new environment
  compaction runs fail until `deploy-backend.yml` has published to it.
- `deploy-frontend.yml` deploys the console through `spa-deploy.yml@v3`.
  `resolve-env` always runs and reports `enabled=false`, so the console job
  skips, while `AWS_DEPLOY_ROLE_ARN` is unset or, off `main`, while
  `STAGING_DEPLOY_ENABLED` is not `true`.
- CI runs `terraform fmt` and `tflint` on `infra/`. It cannot run
  `terraform init` or `validate`: the modules come from the private registry
  `terraform.webbpulse.com`, which returns 401 without credentials. The
  Terraform App's speculative plan on each PR is the validate gate.
- The deploy role trusts only this workspace's Environment
  (`environment:<staging|production>`); the CI role trusts only
  `pull_request`.
- `ci.yml` runs backend, console and e2e local on every PR that touches
  them. The org reusable workflows read CodeArtifact through
  `CI_AWS_ROLE_ARN` when set, otherwise the org `CODEARTIFACT_READ_ROLE_ARN`.
- `e2e.yml` runs on completion of either deploy through `workflow_run`, so the
  workflows keep the names `Deploy Backend` and `Deploy Frontend`.

### Environment variables (`staging`, `production`)

| Variable | From |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | output `github_actions_role_arn` |
| `CI_AWS_ROLE_ARN` | output `github_actions_ci_role_arn` (also needed at repo scope for PR CI) |
| `CODEARTIFACT_DOMAIN_OWNER` | `432410731887` |
| `LAMBDA_ARTIFACT_BUCKET` | `webbpulse-lambda-artifacts-<account>-us-west-2` |
| `CONSOLE_S3_BUCKET`, `CONSOLE_CLOUDFRONT_DISTRIBUTION_ID` | outputs `console_*` |
| `API_BASE_URL` | output `api_url` |
| `STAGING_DEPLOY_ENABLED` | `true` on staging |

## Gotchas

- Keep the primary stack in `us-west-2`: Lambda zips must sit in a
  same-region bucket, Platform's artifact buckets are `us-west-2` only, and
  the shared zip and SPA workflows use one `aws-region` for CodeArtifact and
  S3.
- `fastapi` includes routers lazily, so tests read routes from
  `app.openapi()["paths"]`, not `app.routes`.
