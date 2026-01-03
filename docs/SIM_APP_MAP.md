# Sim app map (local workspace)

This workspace contains the Sim monorepo at `../sim` (relative to `felix/`). The main web app is a Next.js project at `sim/apps/sim`.

## Where things live

- `sim/` — monorepo root (Bun + Turborepo)
  - `package.json` — workspace scripts (`bun run dev`, `bun run dev:full`, etc.)
  - `apps/`
    - `apps/sim/` — **the Sim Studio web app** (Next.js)
      - `app/` — Next.js App Router (UI + API routes)
        - `app/api/**/route.ts` — HTTP API endpoints
      - `stores/` — client state (Zustand stores) for workflows/knowledge/logs/etc.
      - `.env.example` — canonical env vars (DB/auth/security)
    - `apps/docs/` — documentation site (if used)
  - `packages/`
    - `packages/db/` — **DB package** (Drizzle schema + migrations)
      - `schema.ts` — main Drizzle schema (tables like `workflow`, `workflow_blocks`, `api_key`, etc.)
      - `migrations/` — generated SQL migrations
      - `drizzle.config.ts` — Drizzle config
    - `packages/cli/` — CLI (if you need scripted interactions)
    - `packages/ts-sdk/` — TS SDK (programmatic access)

## The “workflow engine” surface area (what Felix calls)

These are the key endpoints Felix integration has been using:

- `apps/sim/app/api/workflows/route.ts`
  - `GET /api/workflows` (optionally `?workspaceId=...`) — list workflows
  - `POST /api/workflows` — create workflow

- `apps/sim/app/api/workflows/[id]/state/route.ts`
  - `PUT /api/workflows/:id/state` — save full workflow state
  - This validates a “workflow state” object (blocks/edges/loops/parallels) and persists to normalized tables.

- `apps/sim/app/api/workflows/[id]/deploy/route.ts`
  - `POST /api/workflows/:id/deploy` — deploy workflow (creates a deployment version, schedules, etc.)

- `apps/sim/app/api/workflows/[id]/execute/route.ts`
  - `POST /api/workflows/:id/execute` — execute workflow
  - Supports SSE streaming if requested; also supports async execution (Trigger.dev) when enabled.
  - Hard requirement: workflow must have a non-null `workspaceId` (returns 500 if missing).

## Auth model (important for mapping behavior)

Auth is “hybrid”:

- `apps/sim/lib/auth/hybrid.ts` (`checkHybridAuth`)
  - **Session cookies** (Better Auth) for browser UI
  - **API key** via `X-API-Key` header for programmatic access (what Felix uses)
  - **Internal JWT** via `Authorization: Bearer ...` for internal/server calls

Because API-key auth can carry a `workspaceId`, API routes often use it as the default workspace context.

## Database model (minimum mental model)

Most workflow data is in these tables (see `packages/db/schema.ts`):

- `workflow` — top-level workflow metadata (`userId`, optional `workspaceId`, `isDeployed`, `variables`, …)
- `workflow_blocks` / `workflow_edges` / `workflow_subflows` — normalized persisted graph
- `workflow_deployment_version` — deployed versions (stores deployed state)
- `workspace`, `workspace_user`, permissions tables — access control
- `api_key` — API keys; used by `X-API-Key` auth

## Local runtime (what has to be up)

Minimum to run Sim locally:

- Postgres (pgvector image is used in `sim/docker-compose.local.yml`)
- Migrations applied (`packages/db` migrations)

Useful files:

- `sim/apps/sim/.env.example` — required env vars:
  - `DATABASE_URL` (required)
  - `BETTER_AUTH_SECRET`, `BETTER_AUTH_URL` (required unless `DISABLE_AUTH=true`)
  - `ENCRYPTION_KEY`, `INTERNAL_API_SECRET`, `API_ENCRYPTION_KEY` (security)
  - optional `ADMIN_API_KEY` for GitOps-style admin endpoints

- `sim/docker-compose.local.yml` — brings up:
  - `simstudio` (Next.js on 3000)
  - `realtime` (socket server on 3002)
  - `migrations` (one-shot)
  - `db` (Postgres)

## High-signal starting points when “mapping it out”

If you want to understand Sim end-to-end quickly, read in this order:

1. `sim/apps/sim/app/api/workflows/route.ts` (create/list)
2. `sim/apps/sim/app/api/workflows/[id]/state/route.ts` (state schema + persistence)
3. `sim/apps/sim/app/api/workflows/[id]/deploy/route.ts` (deployment versioning + schedules)
4. `sim/apps/sim/app/api/workflows/[id]/execute/route.ts` (execution pipeline + SSE)
5. `sim/apps/sim/lib/auth/hybrid.ts` (auth decisions)
6. `sim/packages/db/schema.ts` (tables; search for `workflow`, `api_key`, `workspace`)

