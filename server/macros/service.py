from __future__ import annotations

from typing import List, Optional

from ..config import settings


def default_allowed_macro_tools() -> List[str]:
    """Conservative allowlist for macro runner.

    We can expand this over time, but these should be:
    - deterministic
    - side-effect-light
    - local

    We intentionally exclude tools like web_search/open_url/show_terminal.
    """

    allowed = [
        # Date/time helpers
        "get_current_time",
        "get_current_date",
        "calculate_date",
        "get_day_of_week",
        "time_until",
        # Knowledge + math (local)
        "quick_answer",
        "calculate",
        # Calendar/music are local-ish, but can have side effects; keep them off initially
    ]

    # Allow opt-in expansion through settings later if needed.
    extra: Optional[str] = settings.macro_allowed_tools
    if extra:
        for name in extra.split(","):
            name = name.strip()
            if name:
                allowed.append(name)

    # Stable ordering
    return sorted(set(allowed))
