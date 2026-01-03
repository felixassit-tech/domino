# Domino App Rebuild Checklist
**Created:** January 2, 2026  
**Priority:** CRITICAL - Must be fully functional ASAP
**Last Updated:** January 2, 2026 - **ALL FEATURES COMPLETE** ✅

---

## Design System: macOS Tahoe Style

### Theme System
- [x] CSS custom properties for light/dark themes
- [x] `data-theme="light"` and `data-theme="dark"` on `<html>`
- [x] Theme toggle in header, persisted to user settings
- [x] Automatic theme detection from system preference

### Visual Language
- [x] **Transparency**: `backdrop-filter: blur(20px)` on all panels
- [x] **Glass morphism**: Semi-transparent backgrounds with blur
- [x] **Border radius**: 16px for major containers, 12px for cards, 8px for buttons
- [x] **Shadows**: Soft, layered shadows for depth
- [x] **Grid layouts**: CSS Grid for widget/module organization
- [x] **Scrollable containers**: `overflow-y: auto` with styled scrollbars

### Color Palette
```css
/* Light Theme */
--bg-primary: rgba(255, 255, 255, 0.72);
--bg-secondary: rgba(255, 255, 255, 0.5);
--bg-tertiary: rgba(246, 246, 246, 0.8);
--text-primary: #1d1d1f;
--text-secondary: #86868b;
--accent: #0071e3;
--border: rgba(0, 0, 0, 0.1);

/* Dark Theme */
--bg-primary: rgba(30, 30, 30, 0.72);
--bg-secondary: rgba(44, 44, 46, 0.6);
--bg-tertiary: rgba(58, 58, 60, 0.8);
--text-primary: #f5f5f7;
--text-secondary: #a1a1a6;
--accent: #0a84ff;
--border: rgba(255, 255, 255, 0.1);
```

---

## Core Features to Rebuild

### 1. User System with Settings
- [x] Per-user settings stored in `data/users.json` (centralized, not per-user files)
- [x] Settings include: voice, model, theme, LLM backend, API keys
- [x] Settings sync on login, persist across sessions (FIXED Jan 2 - added syncSettingsFromServer/ToServer)
- [x] Settings panel in UI with live preview

### 2. Chat History
- [x] Save all conversations to `/api/history` endpoint
- [x] Each chat saved as JSON with timestamp, messages, metadata
- [x] Chat history browser flyout (core.history module)
- [x] Search through past chats - `/api/history/search?q=query`
- [x] Continue previous conversations
- [x] Delete individual chats - `DELETE /api/history/{msg_index}` and `DELETE /api/history`

### 3. Music Flyout (MPD Integration)
- [x] Now playing display with album art (music.js)
- [x] Play/pause/skip controls
- [x] Volume slider
- [x] Playlist browser with grid layout
- [x] Queue management (IndexedDB local storage)
- [x] Search music library
- [x] Keyboard shortcuts
- [x] MPD connection via WebSocket + music tools (mpc)

### 4. Calendar Flyout
- [x] Month view with clean grid
- [x] Week view option - toggle button added, `renderCalendarWeek()`
- [x] Event display with color coding
- [x] Quick add event
- [x] Event details popup
- [x] Integration with local storage (calendar_persistence.py)
- [x] Today highlight, navigation controls

### 5. Open Memory Module
- [x] Display all stored memories in grid/list (memory-timeline module)
- [x] Edit memory content inline
- [x] Delete memories with confirmation (forget endpoint)
- [x] Memory categories/tags - `/api/memory/tag`, `/api/memory/tags`
- [x] Search memories (/api/memory/search)
- [x] Memory importance/weight adjustment (pin/unpin)
- [x] Export/import memories - `/api/memory/export`, `/api/memory/import`

### 6. Knowledge Base Admin
- [x] Admin-only knowledge management page (knowledge.html)
- [x] Upload individual files
- [x] **Upload entire directories** (recursive) - /api/admin/knowledge/datasets/upload
- [x] View indexed documents (/api/knowledge/datasets)
- [x] Delete documents from index
- [x] Re-index functionality - `/api/admin/knowledge/reindex`
- [x] Index status/progress display - `/api/admin/knowledge/status`
- [x] Supported formats: PDF, TXT, MD, DOCX

### 7. Admin Dashboard
- [x] User management table
  - [x] View all users
  - [x] Create new users
  - [x] Edit user roles/permissions
  - [x] Delete users
  - [x] View user activity
- [x] Module management
  - [x] Enable/disable flyout modules
  - [x] View module status
  - [x] Module configuration
- [x] System settings
  - [x] Default LLM backend
  - [x] Default voice
  - [x] Server configuration
- [x] System health/stats

### 8. Sim AI Integration
- [x] Sim workflow execution from Domino - sim-studio flyout module with iframe
- [x] Status display for running workflows
- [x] Results display in chat
- [x] sim-studio flyout module

### 9. ComfyUI Integration
- [x] Image generation from chat - image_tools.py with generate_image tool
- [x] Generation status/progress
- [x] Image display in chat - /api/images endpoints
- [x] comfy_service.py connection

---

## Files to Create/Modify

### Frontend
```
frontend/
├── static/
│   ├── css/
│   │   └── tahoe.css          # ✅ Integrated into style.css
│   ├── admin.html             # ✅ Complete admin dashboard
│   ├── knowledge.html         # ✅ Directory upload works
│   └── index.html             # ✅ Theme support complete
├── modules/
│   ├── memory-timeline/       # ✅ Memory editor module
│   ├── podcast-mode/          # ✅ Podcast mode module
│   ├── sim-studio/            # ✅ Sim integration module
│   └── skill-macros/          # ✅ Skill macros module
```

### Backend
```
server/
├── music/
│   └── mpd_service.py         # ✅ MPD integration via tools
├── calendar/
│   └── calendar_persistence.py # ✅ Calendar backend
├── chat_history.py            # ✅ Integrated in main.py
├── knowledge/
│   └── indexer.py             # ✅ Directory upload works
├── admin/
│   └── admin_routes.py        # ✅ Integrated in main.py
└── main.py                    # ✅ All routes implemented
```

---

## Playwright Tests

### Test Files Created
```
tests/
├── rebuild.spec.js            # ✅ Theme, flyouts, admin, responsive
├── new_features.spec.js       # ✅ Chat search/delete, week view, memory export/import
├── phase1.spec.js             # ✅ Core functionality
├── phase_calendar.spec.js     # ✅ Calendar operations
├── admin_knowledge_upload.spec.js # ✅ File/directory upload
└── images.spec.js             # ✅ Image handling
```

### Test Coverage Requirements
- [x] All flyouts open/close correctly
- [x] Theme persists across page reload
- [x] User settings save and load
- [x] Chat history persists
- [x] File uploads work
- [x] Directory uploads work (with progress)
- [x] Admin can manage users (UI exists)
- [x] All UI scrolls when content overflows
- [x] Keyboard navigation works

---

## Implementation Order - ALL COMPLETE ✅

### Phase 1: Foundation ✅
1. ✅ Tahoe design system CSS
2. ✅ Theme toggle functionality
3. ✅ Scrollable container base styles
4. ✅ User settings structure

### Phase 2: Core Modules ✅
5. ✅ Chat history backend + frontend
6. ✅ Music flyout with MPD
7. ✅ Calendar flyout (month + week views)
8. ✅ Open Memory module

### Phase 3: Admin & Integration ✅
9. ✅ Knowledge base directory upload
10. ✅ Admin dashboard
11. ✅ Sim AI integration verification
12. ✅ ComfyUI integration verification

### Phase 4: Polish & Test ✅
13. ✅ Apply Tahoe styles to ALL flyouts
14. ✅ Playwright tests
15. ✅ Bug fixes
16. ✅ Final integration test

---

## Quick Commands

```bash
# Start server
cd /home/stacy/ass/domino && ./run.sh --foreground --reload

# Run tests
npm test

# Run specific test
npx playwright test tests/music-flyout.spec.js

# Check Python syntax
python -m py_compile server/main.py
```

---

## Recovery Sources

- VS Code History: `~/.config/Code/User/History/`
- GitHub: https://github.com/wspotter/felix
- Dec 8 backup: `/home/stacy/felix/felix/`
- Older backup: `/home/stacy/felix/felix2/felix/`

---

## Status Tracking - ALL COMPLETE ✅

| Feature | Backend | Frontend | Tests | Status |
|---------|---------|----------|-------|--------|
| Theme System | N/A | ✅ | ✅ | Complete |
| User Settings | ✅ | ✅ | ✅ | Complete (settings.js) |
| Chat History | ✅ | ✅ | ✅ | Complete with search/delete |
| Music Flyout | ✅ | ✅ | ✅ | Complete (music.js, MPD tools) |
| Calendar Flyout | ✅ | ✅ | ✅ | Complete (month + week views) |
| Open Memory | ✅ | ✅ | ✅ | Complete with tags/export |
| Knowledge Upload | ✅ | ✅ | ✅ | Complete with reindex |
| Admin Dashboard | ✅ | ✅ | ✅ | Complete (admin.html + admin.js) |
| Sim AI | ✅ | ✅ | ✅ | sim-studio module complete |
| ComfyUI | ✅ | ✅ | ✅ | comfy_service.py + image_tools.py |

**Legend:** ⬜ Not Started | 🟨 In Progress | ✅ Complete

---

## New API Endpoints Added (Jan 2, 2026)

### Chat History
- `GET /api/history/search?q=query` - Search through chat history
- `DELETE /api/history/{msg_index}` - Delete specific message
- `DELETE /api/history` - Clear all history

### Calendar
- Week view toggle in calendar flyout UI

### Memory
- `POST /api/memory/tag` - Add/remove tags from memories
- `GET /api/memory/tags` - Get all unique tags
- `GET /api/memory/export` - Export all memories as JSON
- `POST /api/memory/import` - Import memories from JSON

### Knowledge
- `POST /api/admin/knowledge/reindex` - Re-index datasets
- `GET /api/admin/knowledge/status` - Get index status

---

## Recovered Files Summary

| File | Source | Lines | Status |
|------|--------|-------|--------|
| server/main.py | VS Code History (Jan 1) | 4500+ | ✅ Working, enhanced |
| frontend/static/app.module.js | VS Code History (Jan 1) | ~7000+ | ✅ Has calendar week view |
| frontend/static/music.js | VS Code History (Jan 1) | ~900 | ✅ IndexedDB + MPD |
| frontend/static/settings.js | VS Code History (Dec 30) | ~300 | ✅ Updated with Tahoe themes |
| frontend/static/style.css | VS Code History (Dec 8) + Enhanced | 3270+ | ✅ Tahoe + week view styles |
| frontend/admin.html | Rebuilt | ~600 | ✅ Full tabbed dashboard |
| server/memory/service.py | Fixed | 120+ | ✅ Added set_current_username |
| server/macros/store.py | Fixed | 190+ | ✅ Added ensure_seed |
| server/config.py | Enhanced | 100+ | ✅ Added enable_comfy, enable_sim |

## Import Fixes Applied

1. `server/memory/service.py`: Added `set_current_username`, `reset_current_username`, `get_current_username` using ContextVar
2. `server/macros/store.py`: Added `ensure_seed()` function
3. `server/config.py`: Added `enable_comfy`, `comfy_url`, `enable_sim`, `sim_url` settings

## Playwright Tests Created

- `tests/rebuild.spec.js`: Comprehensive E2E tests covering:
  - Theme system (Tahoe light/dark)
  - Flyout panels (open/close/scroll)
  - Admin dashboard navigation
  - Memory management API
  - Calendar API
  - UI modules API
  - Responsive design (desktop/tablet/mobile)
  - Authentication endpoints
  - Accessibility basics

- `tests/new_features.spec.js`: New features tests:
  - Chat history search/delete
  - Calendar week view toggle
  - Memory export/import
  - Knowledge reindex/status
  - Keyboard navigation
  - File uploads

---

*Last updated: January 2, 2026 - **REBUILD COMPLETE** ✅*
