# Sim Local Setup (for Felix↔Sim tools)

This documents the known-good local dev setup used by `script_examples/sim_smoke_test.py`.

## 1) Start Postgres for Sim

From the repo root (this workspace has `sim/` adjacent to `felix/`):

```bash
cd /home/stacy/ass/sim
docker compose -f docker-compose.local.yml up -d db
```

## 2) Configure Sim environment

Create/edit `sim/apps/sim/.env`:

```bash
cat > /home/stacy/ass/sim/apps/sim/.env <<'EOF'
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/simstudio
NEXT_PUBLIC_APP_URL=http://localhost:3000
SIM_EMBED_ALLOWED_ORIGINS=http://localhost:8000
EOF
```

## 3) Apply DB schema (Drizzle)

```bash
cd /home/stacy/ass/sim/apps/sim
bunx drizzle-kit push
```

## 4) Run Sim dev server

```bash
cd /home/stacy/ass/sim/apps/sim
bun dev
```

You should see Sim listening on `http://localhost:3000`.

Note: `SIM_EMBED_ALLOWED_ORIGINS` enables embedding Sim Studio in Felix via an iframe. Set it to your Felix origin (change `8000` if Felix runs on a different port).

## 5) Seed a workspace-bound API key (idempotent)

This creates (or reuses) a Sim user + workspace + admin permission + **workspace API key**, and prints shell exports.

```bash
cd /home/stacy/ass/felix
python script_examples/sim_seed_local.py
```

Copy/paste the printed `export SIM_API_URL=...` and `export SIM_API_KEY=...` lines into your shell.

## 6) Run the Felix↔Sim smoke test

```bash
cd /home/stacy/ass/felix
python script_examples/sim_smoke_test.py
```

Expected: it creates a workflow, saves state, deploys, executes, and prints `{'ok': True, 'source': 'felix-smoke'}`.
