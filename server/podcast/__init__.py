"""Podcast Mode (Feature 3)

Queue-based TTS playback for longer-form scripted content ("episodes").

Design goals:
- Reuse existing TTS streaming + barge-in (`Session.interrupt()` / `playback_done`).
- Local-first persistence under `data/users/<username>/podcast_mode.json`.
- Keep it simple and robust: no external APIs required.
"""
