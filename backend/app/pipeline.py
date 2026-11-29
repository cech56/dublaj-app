PIPELINE_STAGES = ["audio_extraction", "speech_to_text", "speaker_diarization", "translation_to_turkish", "automatic_voice_assignment", "turkish_speech_synthesis", "audio_video_mixing", "mp4_export"]

def run_pipeline(source_path: str, target_language: str = "tr"):
    # Connect licensed ASR, diarization, translation, Turkish TTS and FFmpeg adapters here.
    # Persist a stable voice_id per speaker so the same person keeps the same voice.
    raise NotImplementedError("DUB LAJ processing providers are not configured.")
