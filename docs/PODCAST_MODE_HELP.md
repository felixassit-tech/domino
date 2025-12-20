# Podcast Mode — Help

Podcast Mode turns Felix into a lightweight “podcast producer” you can control from a flyout. You can create episodes, edit segments, queue them up, and control playback.

> If Podcast Mode fails to load, see **Troubleshooting** at the bottom.

## What you can do

- **Create episodes** (title + optional description)
- **Edit an episode script** as JSON "segments" (simple, predictable, copy/paste friendly)
- **Queue** episodes for playback
- **Control playback**: play / pause / skip
- **See live status** while playing (paused/playing, time, current segment)

## Opening Podcast Mode

1. Open the Felix flyout.
2. Click the **Podcast** tab (or the Podcast Mode module name).

## Episodes: create, edit, delete

### Create an episode

- Use the **New episode** button.
- Give it a title.
- Save.

### Edit an episode

- Click an episode in the list.
- Edit the episode’s segments.
- Save.

### Delete an episode

- Use the delete button next to the episode.

## Segments JSON format

Each episode is a list of segments. A segment is one piece of script Felix can speak.

### Minimal example

```json
[
  { "type": "narration", "text": "Welcome back to the show." },
  { "type": "narration", "text": "Today we’re talking about tools." }
]
```

### Common segment types

Felix currently treats `type` as a label for organization/UI and may use it for future styling/voices.

Recommended values:

- `narration` — the main host voice
- `intro` — opening hook
- `outro` — closing / calls to action
- `ad` — sponsor reads
- `note` — internal notes you don’t want spoken (see note below)

### Skipping “notes”

If you want a segment to be *non-spoken*:

- Either **remove it** before playback, or
- Use `{"type":"note","text":"..."}` and keep an eye on updates (some builds may still speak it depending on backend version).

If you see notes being spoken, let me know and I’ll wire `type:"note"` to be skipped in the server playback loop.

## Queue + playback

### Add to queue

- Click **Queue** on an episode.

### Start playback

- Click **Play**.

### Pause

- Click **Pause**.

### Skip

- Click **Skip** to jump to the next segment (or next episode depending on what’s in the queue).

## Live status

When Felix is playing a podcast, the UI shows live status updates (playing/paused + progress). If status doesn’t update, refresh the page or reopen the flyout.

## Tips

- Keep segments short. It’s easier to edit and makes skipping feel snappy.
- Use a consistent style: `intro` → `narration` blocks → `outro`.
- If you want background music, use the **Music** flyout separately (Podcast Mode doesn’t mix audio tracks yet).

## Troubleshooting

### “Failed to load podcast data”

Common causes:

- **Not logged in** (if auth is enabled)
- Server not running / websocket not connected
- API returned an error

Try:

- Refresh the page.
- Confirm Felix shows **Connected**.
- If auth is enabled, log in and retry.

### Playback doesn’t start

- Ensure your episode has at least one segment with a `text` field.
- Check Audio is not muted.

### The UI looks like “old stuff”

Felix has a PWA service worker. If you suspect caching:

- Hard refresh
- Or unregister the service worker in your browser devtools (Application → Service Workers).
