# Tomorrow's Tasks - Dec 9, 2025

## NVIDIA Server Deployment

### On NVIDIA server:
```bash
# 1. Pull latest copilot-dev changes
cd /path/to/felix/repo
git fetch origin
git checkout copilot-dev
git pull origin copilot-dev

# 2. (Optional) Install Playwright for UI tests
source venv/bin/activate
pip install playwright
playwright install chromium

# 3. Set admin token
export ADMIN_TOKEN="your-secure-token-here"

# 4. Restart server
./run.sh
```

## Test on NVIDIA Server

1. **Basic smoke test**: Open http://YOUR_SERVER:8000 and verify:
   - App loads, mic/audio work
   - Settings persist across reload
   - Chat renders messages
   - Flyout close button works (z-index fix)
   - Modal scrolls properly

2. **Admin dashboard**: Visit http://YOUR_SERVER:8000/admin.html
   - Enter admin token
   - Verify health cards show correct data
   - Check sessions table populated
   - View events/logs streaming every 5s

3. **Tool Tutor**: Trigger tool calls and check:
   - Examples injected based on confidence scores
   - Learning system updates confidence after each call
   - Stats tracked in `server/tools/tutor/data/stats.json`

## Expand Playwright Tests

Current coverage (2 tests):
- ✅ Settings persistence across reload
- ✅ Chat renders user message

**Add tests for**:
- Flyout open/close interactions
- Tool rendering (code/browser/terminal flyouts)
- Error handling (network failure, invalid input)
- Admin dashboard access (with/without token)
- Music panel interactions
- History panel functionality
- Settings modal interactions (voice selection, theme toggle)

## Known Issues to Monitor

1. **TTS barge-in**: Binary audio frame flag (`raw_bytes[0]==1`) must be present for smooth interruptions
2. **Knowledge search**: Requires FAISS indices in `/home/stacy/mcpower` and `faiss-cpu` + `sentence-transformers` installed
3. **Music tools**: MPD service must be running for playback
4. **Memory tools**: OpenMemory service on `:8080` required for long-term memory

## Environment Differences

**Dev machine (AMD MI50)**:
- Paths: `/home/stacy/felix/felix`, `/home/stacy/voice-agent/venv` (Playwright)
- AMD ROCm GPU

**NVIDIA production**:
- Different paths (verify venv location)
- NVIDIA CUDA GPU
- May need different WHISPER_DEVICE/OLLAMA_HOST settings

## Git Workflow Notes

- Local changes committed to `copilot-dev` branch
- Pushed to GitHub: commit `9707dad`
- NVIDIA server should pull from `origin/copilot-dev`
- DO NOT merge to main until NVIDIA server tests pass

## Questions to Resolve

1. Does NVIDIA server have Playwright installed?
2. What's the correct ADMIN_TOKEN for production?
3. Are all services running (MPD, OpenMemory, FAISS indices)?
4. Does NVIDIA server use same venv structure?

---
**Last updated**: Dec 8, 2025, 11:47 PM  
**Branch**: copilot-dev  
**Commit**: 9707dad  
**Status**: Pushed to GitHub, awaiting NVIDIA deployment
