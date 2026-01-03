import sys
import os
from pathlib import Path

# Add server directory to path so we can import
sys.path.append(str(Path(__file__).parent / "server"))

from server.tts.piper_tts import PiperTTS
import asyncio

async def main():
    try:
        print("Initializing PiperTTS...")
        tts = PiperTTS(voice="amy")
        print("Synthesizing text...")
        
        audio_bytes = await tts.synthesize("Hello, this is a test of the repaired Piper system.")
            
        print(f"Success! Generated {len(audio_bytes)} bytes of audio.")
        
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    asyncio.run(main())
