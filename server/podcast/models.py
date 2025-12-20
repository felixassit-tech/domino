from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import uuid


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


@dataclass
class PodcastSegment:
    """A single speakable chunk (think: chapter / beat / section)."""

    id: str
    title: str
    text: str
    created_at: str = field(default_factory=now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "text": self.text,
            "created_at": self.created_at,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "PodcastSegment":
        return PodcastSegment(
            id=str(data.get("id") or new_id("seg")),
            title=str(data.get("title") or "Untitled segment"),
            text=str(data.get("text") or ""),
            created_at=str(data.get("created_at") or now_iso()),
        )


@dataclass
class PodcastEpisode:
    id: str
    title: str
    description: str = ""
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    segments: List[PodcastSegment] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "segments": [s.to_dict() for s in self.segments],
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "PodcastEpisode":
        raw_segments = data.get("segments")
        segments: List[PodcastSegment] = []
        if isinstance(raw_segments, list):
            for s in raw_segments:
                if isinstance(s, dict):
                    segments.append(PodcastSegment.from_dict(s))

        return PodcastEpisode(
            id=str(data.get("id") or new_id("ep")),
            title=str(data.get("title") or "Untitled episode"),
            description=str(data.get("description") or ""),
            created_at=str(data.get("created_at") or now_iso()),
            updated_at=str(data.get("updated_at") or now_iso()),
            segments=segments,
        )


@dataclass
class PodcastPlaybackState:
    """Per-user playback state (what episode is queued and where we are)."""

    playing: bool = False
    episode_id: Optional[str] = None
    segment_index: int = 0
    segment_offset_chars: int = 0  # reserved for future resume-in-segment
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "playing": bool(self.playing),
            "episode_id": self.episode_id,
            "segment_index": int(self.segment_index),
            "segment_offset_chars": int(self.segment_offset_chars),
            "updated_at": self.updated_at,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "PodcastPlaybackState":
        return PodcastPlaybackState(
            playing=bool(data.get("playing", False)),
            episode_id=data.get("episode_id") if isinstance(data.get("episode_id"), str) else None,
            segment_index=int(data.get("segment_index", 0) or 0),
            segment_offset_chars=int(data.get("segment_offset_chars", 0) or 0),
            updated_at=str(data.get("updated_at") or now_iso()),
        )


@dataclass
class PodcastUserData:
    episodes: List[PodcastEpisode] = field(default_factory=list)
    playback: PodcastPlaybackState = field(default_factory=PodcastPlaybackState)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "episodes": [e.to_dict() for e in self.episodes],
            "playback": self.playback.to_dict(),
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "PodcastUserData":
        episodes: List[PodcastEpisode] = []
        raw_eps = data.get("episodes") if isinstance(data, dict) else None
        if isinstance(raw_eps, list):
            for e in raw_eps:
                if isinstance(e, dict):
                    episodes.append(PodcastEpisode.from_dict(e))

        playback_raw = data.get("playback") if isinstance(data, dict) else None
        playback = PodcastPlaybackState.from_dict(playback_raw) if isinstance(playback_raw, dict) else PodcastPlaybackState()

        return PodcastUserData(episodes=episodes, playback=playback)
