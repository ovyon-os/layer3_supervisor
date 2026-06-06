#!/usr/bin/env bashio
set -e

CONFIG_PATH=/data/options.json

LANGUAGE=$(bashio::config 'language')
WAKE_WORD=$(bashio::config 'wake_word')
LOG_LEVEL=$(bashio::config 'log_level')

echo "Starting Aion Voice Assistant..."
echo "  Language: $LANGUAGE"
echo "  Wake word: $WAKE_WORD"
echo "  Log level: $LOG_LEVEL"

CONFIG_FILE=/app/aion/config.yaml

cat > "$CONFIG_FILE" << YAMLEOF
wake_word: "$WAKE_WORD"
language: "$LANGUAGE"
stt_model: "base"
llm_model: "Qwen2.5-7B-Instruct-Q4_K_M"
tts_model: "fr_FR-mls-medium"
mic_device: 0
speaker_device: 0
energy_threshold: 2000
audio_sample_rate: 16000
models_dir: /data/models
YAMLEOF

if [ "$LOG_LEVEL" = "debug" ]; then
    exec python3 -m aion start --config "$CONFIG_FILE" --verbose
else
    exec python3 -m aion start --config "$CONFIG_FILE"
fi
