#!/usr/bin/env python3
"""Seed a local Sim (Postgres) with a workspace-bound API key.

This script is intentionally "ops-friendly": it shells out to `docker exec ... psql`
so it works without installing any DB client libraries in the Felix venv.

It is idempotent:
- Reuses an existing seeded user/workspace/permission if present
- Reuses an existing workspace API key if present

Prints `export ...` lines you can eval in your shell.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shlex
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class SeedConfig:
    db_container: str
    db_name: str
    db_user: str
    api_url: str
    seed_email: str
    seed_user_name: str
    seed_workspace_name: str


def _run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, check=False, text=True, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            f"  cmd: {shlex.join(cmd)}\n"
            f"  exit: {proc.returncode}\n"
            f"  stdout: {proc.stdout.strip()}\n"
            f"  stderr: {proc.stderr.strip()}\n"
        )
    return proc.stdout


def _psql(cfg: SeedConfig, sql: str) -> str:
    # -t: tuples only, -A: unaligned, -c: command
    return _run(
        [
            "docker",
            "exec",
            "-i",
            cfg.db_container,
            "psql",
            "-U",
            cfg.db_user,
            "-d",
            cfg.db_name,
            "-tAc",
            sql,
        ]
    ).strip()


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ensure_docker_container(cfg: SeedConfig) -> None:
    out = _run(["docker", "ps", "--format", "{{.Names}}"])
    names = {line.strip() for line in out.splitlines() if line.strip()}
    if cfg.db_container not in names:
        raise RuntimeError(
            f"Docker container '{cfg.db_container}' is not running. "
            "Start it (e.g. `docker compose -f docker-compose.local.yml up -d db`) and retry."
        )


def _ensure_user(cfg: SeedConfig) -> str:
    email = _sql_str(cfg.seed_email)
    existing = _psql(cfg, f"select id from \"user\" where email={email} limit 1;")
    if existing:
        return existing

    user_id = os.environ.get("SIM_SEED_USER_ID", "felix_local_user")
    name = _sql_str(cfg.seed_user_name)

    _psql(
        cfg,
        "\n".join(
            [
                "insert into \"user\" (id, name, email, email_verified, image, created_at, updated_at, is_super_user)",
                f"values ({_sql_str(user_id)}, {name}, {email}, true, null, now(), now(), false);",
            ]
        ),
    )

    return user_id


def _ensure_workspace(cfg: SeedConfig, user_id: str) -> str:
    ws_name = _sql_str(cfg.seed_workspace_name)
    user_id_sql = _sql_str(user_id)

    existing = _psql(
        cfg,
        "\n".join(
            [
                "select id from workspace",
                f"where owner_id={user_id_sql} and name={ws_name}",
                "limit 1;",
            ]
        ),
    )
    if existing:
        return existing

    workspace_id = os.environ.get("SIM_SEED_WORKSPACE_ID", "felix_local_workspace")

    _psql(
        cfg,
        "\n".join(
            [
                "insert into workspace (id, name, owner_id, billed_account_user_id, allow_personal_api_keys, created_at, updated_at)",
                f"values ({_sql_str(workspace_id)}, {ws_name}, {user_id_sql}, {user_id_sql}, true, now(), now());",
            ]
        ),
    )

    return workspace_id


def _ensure_workspace_admin_permission(cfg: SeedConfig, user_id: str, workspace_id: str) -> None:
    perm_id = os.environ.get("SIM_SEED_PERMISSION_ID", "felix_local_workspace_admin")

    _psql(
        cfg,
        "\n".join(
            [
                "insert into permissions (id, user_id, entity_type, entity_id, permission_type)",
                f"values ({_sql_str(perm_id)}, {_sql_str(user_id)}, 'workspace', {_sql_str(workspace_id)}, 'admin')",
                "on conflict (user_id, entity_type, entity_id)",
                "do update set permission_type = excluded.permission_type, updated_at = now();",
            ]
        ),
    )


def _ensure_workspace_api_key(cfg: SeedConfig, user_id: str, workspace_id: str) -> str:
    existing = _psql(
        cfg,
        "\n".join(
            [
                "select key from api_key",
                f"where type='workspace' and workspace_id={_sql_str(workspace_id)} and user_id={_sql_str(user_id)}",
                "order by created_at desc",
                "limit 1;",
            ]
        ),
    )
    if existing:
        return existing

    api_key_id = os.environ.get("SIM_SEED_API_KEY_ID", "felix_local_workspace_key")
    api_key_name = _sql_str(os.environ.get("SIM_SEED_API_KEY_NAME", "Felix Local"))

    # Use legacy 'sim_' format so Sim can authenticate without API_ENCRYPTION_KEY configured.
    key = "sim_" + secrets.token_urlsafe(32)

    _psql(
        cfg,
        "\n".join(
            [
                "insert into api_key (id, user_id, name, key, type, workspace_id, created_by)",
                f"values ({_sql_str(api_key_id)}, {_sql_str(user_id)}, {api_key_name}, {_sql_str(key)}, 'workspace', {_sql_str(workspace_id)}, {_sql_str(user_id)});",
            ]
        ),
    )

    return key


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--db-container",
        default=os.environ.get("SIM_DB_CONTAINER", "sim-db-1"),
        help="Docker container name for Sim Postgres (default: sim-db-1)",
    )
    p.add_argument(
        "--db-name",
        default=os.environ.get("SIM_DB_NAME", "simstudio"),
        help="Database name inside Postgres (default: simstudio)",
    )
    p.add_argument(
        "--db-user",
        default=os.environ.get("SIM_DB_USER", "postgres"),
        help="Database user (default: postgres)",
    )
    p.add_argument(
        "--api-url",
        default=os.environ.get("SIM_API_URL", "http://localhost:3000"),
        help="Sim API base URL to print (default: http://localhost:3000)",
    )
    p.add_argument(
        "--email",
        default=os.environ.get("SIM_SEED_EMAIL", "felix-local@local"),
        help="Seed user email (default: felix-local@local)",
    )
    p.add_argument(
        "--user-name",
        default=os.environ.get("SIM_SEED_USER_NAME", "Felix Local"),
        help="Seed user name (default: Felix Local)",
    )
    p.add_argument(
        "--workspace-name",
        default=os.environ.get("SIM_SEED_WORKSPACE_NAME", "Local Workspace"),
        help="Seed workspace name (default: Local Workspace)",
    )
    args = p.parse_args()

    cfg = SeedConfig(
        db_container=args.db_container,
        db_name=args.db_name,
        db_user=args.db_user,
        api_url=args.api_url,
        seed_email=args.email,
        seed_user_name=args.user_name,
        seed_workspace_name=args.workspace_name,
    )

    _ensure_docker_container(cfg)

    user_id = _ensure_user(cfg)
    workspace_id = _ensure_workspace(cfg, user_id)
    _ensure_workspace_admin_permission(cfg, user_id, workspace_id)
    api_key = _ensure_workspace_api_key(cfg, user_id, workspace_id)

    sys.stdout.write(f"export SIM_API_URL={shlex.quote(cfg.api_url)}\n")
    sys.stdout.write(f"export SIM_API_KEY={shlex.quote(api_key)}\n")
    sys.stdout.write(f"export SIM_WORKSPACE_ID={shlex.quote(workspace_id)}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
