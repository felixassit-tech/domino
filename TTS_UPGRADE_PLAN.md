# 🎓 Felix TTS Upgrade Plan: Cloning & Emotions
> **A Developer's Guide to Next-Gen Voice Synthesis**

This document outlines a comprehensive plan to upgrade Felix's Text-to-Speech (TTS) capabilities. It is designed as a **learning exercise** for developers new to Python, Audio Processing, and AI integration.

---

## 🎯 Objective
Transform Felix from a standard TTS assistant into an emotionally intelligent, voice-cloning powerhouse.

**Key Features to Build:**
1.  **Voice Cloning:** Ability to mimic a user's voice from a short audio sample.
2.  **Emotional Synthesis:** Modulating voice output (happy, sad, angry, whispered) based on context.
3.  **Dynamic Switching:** Seamlessly toggling between "Fast/Efficient" (Piper) and "High-Fidelity/Expressive" (Cloning) modes.

---

## 📚 Prerequisite Knowledge
Before starting, familiarize yourself with these concepts in the codebase:
-   **`server/tts/piper_tts.py`**: The current implementation. Notice how it takes text and yields audio bytes.
-   **`server/config.py`**: Where `tts_engine` is defined.
-   **AsyncIO**: Python's asynchronous programming model (used heavily in Felix).

---

## 🚀 Phase 1: The Architecture (Interface Design)
**Goal:** Create a standard "contract" that any TTS engine must follow. This allows us to swap engines easily.

### Exercise 1: Define the Abstract Base Class
Create a new file `server/tts/base.py`.
Define a class `BaseTTS` that enforces the following methods:
-   `synthesize(text: str) -> bytes`: Returns complete audio.
-   `generate_audio(text: str) -> AsyncGenerator[bytes, None]`: Streams audio chunks.
-   `set_voice(voice_id: str)`: Switches voices.
-   `set_emotion(emotion: str)`: **(New)** Sets the emotional tone.

**Learning Point:** *Polymorphism*. By making `PiperTTS` and our future `CloneTTS` inherit from `BaseTTS`, the rest of the application doesn't need to know *which* engine is running.

---

## 🧬 Phase 2: Voice Cloning (The "Clone" Engine)
**Goal:** Integrate a Voice Cloning library. We recommend **Coqui TTS (XTTS)** or **OpenVoice** for local, high-quality cloning.

### Exercise 2: The `CloneTTS` Class
1.  **Dependencies:** Add `TTS` (Coqui) to `requirements.txt`. *Note: This is heavy! It requires PyTorch.*
2.  **Implementation:** Create `server/tts/clone_tts.py`.
3.  **The Logic:**
    ```python
    from TTS.api import TTS
    
    class CloneTTS:
        def __init__(self):
            # Load the model (this takes time/RAM!)
            self.tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to("cuda")
            
        def synthesize(self, text, speaker_wav="user_sample.wav", language="en"):
            # The magic line
            return self.tts.tts(text=text, speaker_wav=speaker_wav, language=language)
    ```

### 🔴 Special Note: AMD GPUs (ROCm)
If you are using an AMD GPU, standard CUDA won't work. You need **ROCm**.
1.  **Install PyTorch for ROCm:**
    ```bash
    pip3 install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/rocm6.0
    ```
2.  **Code Compatibility:**
    PyTorch maps `cuda` calls to ROCm automatically. So `.to("cuda")` **still works** on AMD!
3.  **Consumer Cards (RX 6000/7000):**
    If you crash, you might need to spoof a supported workstation card:
    ```bash
    export HSA_OVERRIDE_GFX_VERSION=10.3.0
    ```

4.  **Challenge:** XTTS is slow. How do you handle the delay?
    *   *Hint:* Implement the `generate_audio` streaming method using the model's streaming API if available, or synthesize sentences in parallel.

---

## 🎭 Phase 3: Emotional Intelligence
**Goal:** Make the voice sound "Happy" when the user shares good news, or "Sympathetic" when they are sad.

### Exercise 3: Sentiment Analysis
We need to know *what* emotion to use.
1.  **Modify `server/llm/ollama.py`**:
    -   Ask the LLM to output an emotion tag alongside the text.
    -   *Example Prompt Injection:* "Prepend your response with [HAPPY], [SAD], [NEUTRAL], or [ANGRY]."
2.  **Parser Logic:**
    -   Write a regex parser in `server/main.py` to strip the tag (e.g., `[HAPPY]`) and pass it to `tts.set_emotion("happy")`.

### Exercise 4: Applying Emotion (SSML & Prompting)
-   **For Piper:** Piper has limited emotion support, but you can vary `speaking_rate` and `pitch` (if supported via SSML tags).
-   **For Clone (XTTS):** XTTS v2 supports "conditioning". You can have reference audio files for different emotions:
    -   `emotions/happy.wav` (A recording of someone laughing/talking excitedly)
    -   `emotions/sad.wav` (A recording of someone speaking slowly/sadly)
    -   When `set_emotion("happy")` is called, swap the `speaker_wav` to the happy reference.

---

## 🔌 Phase 4: Integration & Switching
**Goal:** Wire it all up in `server/main.py`.

### Exercise 5: The Factory Pattern
Modify `server/main.py` to load the correct engine based on config.

```python
# Pseudo-code for server/main.py
def get_tts_engine():
    if settings.tts_engine == "clone":
        return CloneTTS()
    else:
        return PiperTTS()
```

### Exercise 6: The "Hybrid" Mode (Advanced)
**Challenge:** Cloning is computationally expensive and slow. Piper is fast.
**Task:** Implement a logic where:
-   Short, functional responses ("Okay", "I'm on it") use **Piper**.
-   Long, storytelling responses use **CloneTTS**.

---

## 🛠️ Developer Checklist (Your Homework)

- [ ] **Refactor:** Extract `BaseTTS` interface.
- [ ] **Install:** Set up a separate virtual environment for Coqui TTS (it conflicts with many things!).
- [ ] **Code:** Implement `CloneTTS` class in `server/tts/clone_tts.py`.
- [ ] **Data:** Record 3 clean audio samples of your own voice (10 seconds each).
- [ ] **Logic:** Update `server/main.py` to handle the `[EMOTION]` tags from the LLM.
- [ ] **UI:** (Optional) Add a "Voice Settings" panel in the frontend to upload reference audio.

## ⚠️ Common Pitfalls
1.  **Latency:** Cloning models can take 2-3 seconds to start. Streaming is crucial.
2.  **VRAM:** XTTS requires ~4GB+ VRAM. Ensure your GPU can handle it alongside the LLM (Ollama).
3.  **Dependencies:** Audio libraries (ffmpeg, portaudio) are often missing on Linux.

---
*Good luck! This upgrade will significantly increase the "human" feel of Felix.*
