from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import settings
from .models import Macro, MacroStep, now_iso


def _user_dir(username: str) -> Path:
    return Path(settings.data_dir).resolve() / "users" / username


def _macros_path(username: str) -> Path:
    return _user_dir(username) / "macros.json"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
    tmp.replace(path)


def _load_raw(username: str) -> List[Dict[str, Any]]:
    path = _macros_path(username)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
    except Exception:
        return []
    return []


def _save_raw(username: str, items: List[Dict[str, Any]]) -> None:
    _atomic_write_json(_macros_path(username), items)


def _make_id(name: str) -> str:
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


@dataclass
class MacroRunEvent:
    type: str  # started|step_started|step_result|completed|error
    step_index: Optional[int] = None
    tool: Optional[str] = None
    title: Optional[str] = None
    success: Optional[bool] = None
    result: Any = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "step_index": self.step_index,
            "tool": self.tool,
            "title": self.title,
            "success": self.success,
            "result": self.result,
            "error": self.error,
        }


class MacroStore:
    """Per-user JSON macro store."""

    def list(self, username: str) -> List[Macro]:
        out: List[Macro] = []
        for raw in _load_raw(username):
            steps_raw = raw.get("steps") or []
            steps = [
                MacroStep(
                    tool=str(s.get("tool") or ""),
                    arguments=dict(s.get("arguments") or {}),
                    title=s.get("title"),
                )
                for s in steps_raw
                if isinstance(s, dict)
            ]
            out.append(
                Macro(
                    id=str(raw.get("id") or _make_id(str(raw.get("name") or "macro"))),
                    name=str(raw.get("name") or ""),
                    description=str(raw.get("description") or ""),
                    created_at=str(raw.get("created_at") or now_iso()),
                    updated_at=str(raw.get("updated_at") or now_iso()),
                    steps=steps,
                    tags=list(raw.get("tags") or []),
                )
            )
        return out

    def get(self, username: str, macro_id: str) -> Optional[Macro]:
        for m in self.list(username):
            if m.id == macro_id:
                return m
        return None

    def upsert(
        self,
        username: str,
        name: str,
        description: str,
        steps: List[Dict[str, Any]],
        tags: Optional[List[str]] = None,
        macro_id: Optional[str] = None,
    ) -> Macro:
        existing = self.list(username)
        mid = macro_id or _make_id(name)
        now = now_iso()

        new_steps = [
            {
                "tool": str(s.get("tool") or ""),
                "arguments": dict(s.get("arguments") or {}),
                "title": s.get("title"),
            }
            for s in steps
            if isinstance(s, dict)
        ]

        # preserve created_at if updating
        created_at = now
        for m in existing:
            if m.id == mid:
                created_at = m.created_at

        raw = {
            "id": mid,
            "name": name,
            "description": description,
            "created_at": created_at,
            "updated_at": now,
            "steps": new_steps,
            "tags": list(tags or []),
        }

        # replace or append
        out_raw: List[Dict[str, Any]] = []
        replaced = False
        for m in _load_raw(username):
            if str(m.get("id")) == mid:
                out_raw.append(raw)
                replaced = True
            else:
                out_raw.append(m)
        if not replaced:
            out_raw.append(raw)

        _save_raw(username, out_raw)
        return self.get(username, mid) or Macro(
            id=mid,
            name=name,
            description=description,
            created_at=created_at,
            updated_at=now,
            steps=[MacroStep(tool=s["tool"], arguments=s["arguments"], title=s.get("title")) for s in new_steps],
            tags=list(tags or []),
        )

    def delete(self, username: str, macro_id: str) -> bool:
        raw = _load_raw(username)
        before = len(raw)
        raw = [m for m in raw if str(m.get("id")) != str(macro_id)]
        if len(raw) != before:
            _save_raw(username, raw)
            return True
        return False


def ensure_seed(username: str) -> None:
    """Ensure the user's macros directory exists (no default macros seeded yet)."""
    path = _macros_path(username)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        _save_raw(username, [])
