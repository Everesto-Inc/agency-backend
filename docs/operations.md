# CI pipeline & operating the app

> **Deployment (CD)** — how the six images run on the cluster (workloads, jobs, secrets, URLs, data, dashboards,
> deploy / rollback): the [agency-backend-gitops docs](/catalog/default/resource/agency-backend-gitops/docs).
> This page is the **CI** side: from a commit to images in ghcr.io. CI never deploys.

## CI (Loop, managed by Backstage)

`.github/workflows/ci.yml` calls the platform pipeline **Loop** (`Everesto-Inc/loop`, pinned to **v1.2.0** by commit SHA)
in two jobs. Backstage → Pipelines → **Edit pipeline** flips its switches.

```mermaid
flowchart LR
  C[push / PR] --> L
  subgraph L["loop — all checks at the same time"]
    direction TB
    G[Gitleaks] ~~~ T[Trivy deps] ~~~ U["tests: bash ci/test.sh"] ~~~ R["lint: ruff + hadolint"] ~~~ S[Semgrep] ~~~ B["image agency-edge-gateway<br/>(cached build + Trivy)"]
  end
  U --> Q[SonarQube quality gate]
  L & Q -->|all passed| I["images (matrix of 5)<br/>cached build + Trivy + push"]
  I --> GH[(ghcr.io/everesto-inc/agency-*:sha-&lt;7&gt;)]
```

| Job | Runs | Switches |
|---|---|---|
| `loop` | in parallel: Gitleaks (secrets) · Trivy (dependencies) · `bash ci/test.sh` (ruff + every package's tests + OpenAPI specs up to date) · lint (ruff, hadolint on the Dockerfile) · Semgrep · image `agency-edge-gateway` (build + Trivy image scan). **SonarQube** starts as soon as the tests hand over their coverage. The image is pushed only when every check passed (main only) | tests, lint, semgrep, sonarqube on · trivy `report` |
| `images` | after `loop` passed, one Loop call per image — no second quality run: `agency-model-gateway`, `agency-topic-ev-research` (+ Playwright), `agency-topic-product-finder`, `agency-topic-finance`, `agency-quality-worker` | tests / semgrep / sonarqube off · trivy `report` |

Docker layers are cached in GitHub Actions (one cache per image): a code-only change skips the dependency install
layers, so the five images usually build in well under a minute each.

| Event | Result |
|---|---|
| pull request | everything above; images are built and scanned, **not pushed** |
| push to `main` | same + all six images pushed as `sha-<7>`; ghcr.io keeps the last 5 per image |
| a newer push to the same branch | cancels the run still going (`main` too — the next run's images contain both commits) |
| docs only (`docs/`, `mkdocs.yml`, `*.md`, `catalog-info.yaml`) | no run, no new images (pull requests too) |

- **One Dockerfile, six images**: `--build-arg SERVICE=<package> --build-arg MODULE=<asgi app>` (table in
  `ci/README.md`). All six share one tag because they share one schema and one API contract — they are deployed
  together.
- **linux/arm64** on the native `ubuntu-24.04-arm` runner (the cluster is ARM).
- **Secrets**: only `SONAR_TOKEN` is passed to Loop (never `secrets: inherit`). Without it Loop skips SonarQube with a
  notice — Backstage's access sync restores a missing token, and the Quality tab says when a run skipped it.
- **Local**: `bash ci/test.sh` runs the same lint + tests.
- `ci/legacy-ci-cd.yaml` is the pre-platform pipeline (inactive, kept as reference).

`main` is protected: pull request + 1 approval; CODEOWNERS for CI and catalog files (`orchid-maintainers`).

## Operating the app

Application-level checks, through the admin API (or the web app's Admin pages). Cluster-level operations (pods,
jobs, logs, restarts, secrets) are in the [CD docs](/catalog/default/resource/agency-backend-gitops/docs/operations/).

| Question | How |
|---|---|
| Is a service healthy? | `GET /health/ready` (database + Redis reachable) |
| Who spent what? | `GET /api/v1/admin/dashboard?month=YYYY-MM` · Grafana *Agency* dashboard (Backstage → agency-backend-gitops → Monitoring) |
| Why was a run slow / expensive? | `GET /api/v1/admin/runs/{request_id}/calls` — every LLM call with model, tier, reason, cost |
| Model provider problems | `GET /api/v1/admin/metrics/models` (error rate, fallbacks, p95) |
| Quality dropping? | `GET /api/v1/admin/quality` (offline evals, online judge, drift) |
| Deactivate / reactivate a user | `POST /api/v1/admin/users/{id}/disable` (sessions revoked) · `…/enable` — or Admin → Users |
| Change a user's questions per day | Admin → Users → ⋯ → Daily questions (default 20: `default_daily_questions` in `config/plans.yaml`) |
| Look at Redis | [redis.everesto.live](https://redis.everesto.live) (platform-team) |
