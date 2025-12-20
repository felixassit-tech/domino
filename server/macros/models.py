from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class MacroStep:
    tool: str
    arguments: Dict[str, Any]
    title: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "arguments": self.arguments,
            "title": self.title,
        }


@dataclass
class Macro:
    id: str
    name: str
    description: str
    created_at: str
    updated_at: str
    steps: List[MacroStep]
    tags: List[str]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "steps": [s.to_dict() for s in self.steps],
            "tags": list(self.tags or []),
        }


def now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"
