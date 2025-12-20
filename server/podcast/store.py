from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Optional

from ..storage.local_persistence import _user_dir, load_json, atomic_write_json
from .models import (
    PodcastEpisode,
    PodcastSegment,
    PodcastPlaybackState,
    PodcastUserData,
    now_iso,
    new_id,
)


def podcast_path(username: str, base_dir: Optional[Path] = None) -> Path:
    return _user_dir(username, base_dir) / "podcast_mode.json"


class PodcastStore:
    """Local-first per-user store for Podcast Mode."""

    def load(self, username: str, base_dir: Optional[Path] = None) -> PodcastUserData:
        raw = load_json(podcast_path(username, base_dir))
        if isinstance(raw, dict):
            return PodcastUserData.from_dict(raw)
        return PodcastUserData()

    def save(self, username: str, data: PodcastUserData, base_dir: Optional[Path] = None) -> None:
        atomic_write_json(podcast_path(username, base_dir), data.to_dict())

    def list_episodes(self, username: str) -> list[PodcastEpisode]:
        data = self.load(username)
        return list(data.episodes)

    def get_episode(self, username: str, episode_id: str) -> Optional[PodcastEpisode]:
        data = self.load(username)
        return next((e for e in data.episodes if e.id == episode_id), None)

    def upsert_episode(
        self,
        username: str,
        title: str,
        description: str = "",
        episode_id: Optional[str] = None,
        segments: Optional[list[dict]] = None,
    ) -> PodcastEpisode:
        data = self.load(username)
        eid = episode_id or new_id("ep")

        existing_idx = next((i for i, e in enumerate(data.episodes) if e.id == eid), None)
        segs: list[PodcastSegment] = []
        if isinstance(segments, list):
            for s in segments:
                if isinstance(s, dict):
                    # Fill defaults and normalize.
                    sid = str(s.get("id") or new_id("seg"))
                    segs.append(
                        PodcastSegment(
                            id=sid,
                            title=str(s.get("title") or "Untitled segment"),
                            text=str(s.get("text") or ""),
                            created_at=str(s.get("created_at") or now_iso()),
                        )
                    )

        if existing_idx is None:
            ep = PodcastEpisode(
                id=eid,
                title=title or "Untitled episode",
                description=description or "",
                segments=segs,
            )
            data.episodes.append(ep)
        else:
            cur = data.episodes[existing_idx]
            ep = replace(
                cur,
                title=title or cur.title,
                description=description if description is not None else cur.description,
                updated_at=now_iso(),
                segments=segs if segments is not None else cur.segments,
            )
            data.episodes[existing_idx] = ep

        self.save(username, data)
        return ep

    def delete_episode(self, username: str, episode_id: str) -> bool:
        data = self.load(username)
        before = len(data.episodes)
        data.episodes = [e for e in data.episodes if e.id != episode_id]

        # If you delete the currently queued episode, reset playback.
        if data.playback.episode_id == episode_id:
            data.playback = PodcastPlaybackState(playing=False, episode_id=None, segment_index=0, segment_offset_chars=0)

        if len(data.episodes) == before:
            return False
        self.save(username, data)
        return True

    def set_playback(self, username: str, playback: PodcastPlaybackState) -> PodcastPlaybackState:
        data = self.load(username)
        playback.updated_at = now_iso()
        data.playback = playback
        self.save(username, data)
        return playback

    def get_playback(self, username: str) -> PodcastPlaybackState:
        data = self.load(username)
        return data.playback
