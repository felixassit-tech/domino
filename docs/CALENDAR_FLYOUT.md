# Calendar Flyout (Right-Side Panel)

Felix includes a **Calendar flyout** that behaves like an Apple/Google-style right-side panel.
It supports:

- **Notes** (quick text)
- **Appointments** (start/end time)
- **Reminders** (remind-at time)

It is **per-user** when auth is enabled.

---

## UI behavior ("vertical on the far right")

- The flyout is a **vertical panel fixed to the right edge** of the screen.
- When open on desktop, the main UI stays visible and **reserves space** for the panel.
- On small screens, the flyout can take the full width (overlay style), but the main content is not forcibly hidden by CSS.

Implementation note:
- Styling lives in `frontend/static/style.css` under **Flyout Panel System**.
- Flyout open/close is controlled by `openFlyout()` / `closeFlyout()` in `frontend/static/app.module.js`.

---

## Persistence (per user)

When auth is enabled, calendar items are stored per username:

- `data/users/<username>/calendar.json`

When auth is disabled, Felix uses a shared bucket:

- `data/users/default/calendar.json`

The persistence helpers are in:

- `server/storage/calendar_persistence.py`

Each calendar item is stored as a JSON object like:

- `id` (UUID string)
- `type`: `appointment | reminder | note`
- `title`, `description`
- `start_at`, `end_at`, `remind_at` (ISO timestamps)
- `tags` (array of strings)
- `created_at`, `updated_at`

---

## Default US holidays seeding (option 1)

Felix seeds a small default set of **US holidays** for new users **only if their calendar is empty**.

Key properties:

- **Idempotent**: the seeding runs only when the persisted calendar file has zero items.
- **Non-destructive**: if the user has *any* existing entries, no seeding occurs.
- **No external deps**: dates are a curated list.

The seeding logic is implemented in:

- `server/main.py` (`_seed_us_holidays_if_empty`)

The current holiday entries:

- New Year's Day
- Martin Luther King Jr. Day
- Presidents' Day
- Memorial Day
- Independence Day
- Labor Day
- Veterans Day
- Thanksgiving Day
- Christmas Day

Each seeded item:

- is an `appointment`
- uses `tags: ["holiday", "us"]`
- has `description: "US holiday (seeded)"`

### Important: admin calendar safety

If you manually edit `data/users/admin/calendar.json`, Felix will **not** overwrite it as long as it’s not empty.

---

## API endpoints

These endpoints are served by `server/main.py`:

- `GET /api/calendar` → list items (also triggers holiday seeding if empty)
- `POST /api/calendar` → create
- `PATCH /api/calendar/{item_id}` → update
- `DELETE /api/calendar/{item_id}` → delete

Auth:

- With auth enabled: browser login sets cookie `felix_session` (preferred).
	- Headers like `Authorization: Bearer <token>` / `X-Admin-Token` are legacy/admin fallbacks used mainly by tests/scripts.
- With auth disabled: uses shared `default`.
