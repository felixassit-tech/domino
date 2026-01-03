#!/bin/bash
set -e

PIPER_URL="https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz"
INSTALL_DIR="piper"

echo "Reinstalling Piper TTS..."

cd "$INSTALL_DIR"

if [ -d "piper/voices" ]; then
    echo "Preserving voices..."
    mv piper/voices .
else
    echo "No voices found to preserve."
fi

echo "Removing broken Piper installation..."
rm -rf piper

echo "Downloading Piper from $PIPER_URL..."
wget -q "$PIPER_URL"

echo "Extracting..."
tar xf piper_linux_x86_64.tar.gz
rm piper_linux_x86_64.tar.gz

if [ -d "voices" ]; then
    echo "Restoring voices..."
    # If the new installation has a voices dir (it shouldn't, but just in case), merge/overwrite
    mkdir -p piper/voices
    mv voices/* piper/voices/
    rmdir voices
fi

echo "Verifying installation..."
ls -l piper/libpiper_phonemize.so*

echo "Testing binary..."
./piper/piper --version

echo "Done!"
