from __future__ import annotations

from dataclasses import replace
from typing import Optional

from .models import PodcastEpisode, PodcastPlaybackState
from .store import PodcastStore


class PodcastService:
    """Thin service layer over PodcastStore.

    Keeps validations and convenience methods in one place.
    """

    def __init__(self, store: Optional[PodcastStore] = None):
        self.store = store or PodcastStore()

    def list_episodes(self, username: str) -> list[PodcastEpisode]:
        eps = self.store.list_episodes(username)
        if eps:
            return eps

        # Seed a tiny demo episode so Podcast Mode feels alive immediately.
        # Idempotent: only runs when no episodes exist.
        seeded = self.store.upsert_episode(
            username,
            title="Felix FM: Welcome to Podcast Mode",
            description="A tiny starter episode so you can hit Play right away.",
            segments=[
                {
                    "title": "Cold open",
                    "text": "Welcome to Felix F M. This is Podcast Mode. You can pause me, skip chapters, or just talk over me to barge in.",
                },
                {
                    "title": "What this is",
                    "text": "Podcast Mode is a queue of chapters that Felix reads aloud with the normal text to speech system. The cool part: it obeys the same barge in rules as normal speaking.",
                },
                {
                    "title": "Try it",
                    "text": "Hit play, then say something out loud. Felix should stop immediately and listen. When you're ready, hit play again to continue.",
                },
            ],
        )
        return [seeded]

    def get_episode(self, username: str, episode_id: str) -> Optional[PodcastEpisode]:
        return self.store.get_episode(username, episode_id)

    def upsert_episode(
        self,
        username: str,
        *,
        title: str,
        description: str = "",
        episode_id: Optional[str] = None,
        segments: Optional[list[dict]] = None,
    ) -> PodcastEpisode:
        title = (title or "").strip() or "Untitled episode"
        description = description or ""
        return self.store.upsert_episode(
            username,
            title=title,
            description=description,
            episode_id=episode_id,
            segments=segments,
        )

    def delete_episode(self, username: str, episode_id: str) -> bool:
        return self.store.delete_episode(username, episode_id)

    def get_playback(self, username: str) -> PodcastPlaybackState:
        return self.store.get_playback(username)

    def queue_episode(self, username: str, episode_id: str, *, start_index: int = 0) -> PodcastPlaybackState:
        start_index = max(0, int(start_index or 0))
        pb = self.get_playback(username)
        pb = replace(pb, episode_id=episode_id, segment_index=start_index, playing=False, segment_offset_chars=0)
        return self.store.set_playback(username, pb)

    def set_playing(self, username: str, playing: bool) -> PodcastPlaybackState:
        pb = self.get_playback(username)
        pb = replace(pb, playing=bool(playing))
        return self.store.set_playback(username, pb)

    def skip(self, username: str, *, delta: int = 1) -> PodcastPlaybackState:
        pb = self.get_playback(username)
        pb = replace(pb, segment_index=max(0, pb.segment_index + int(delta or 1)), segment_offset_chars=0)
        return self.store.set_playback(username, pb)
