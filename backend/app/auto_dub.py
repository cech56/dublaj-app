import os
import logging
import socket
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlparse

import requests
from faster_whisper import WhisperModel
from gradio_client import Client

import wave
import numpy as np

_model = None
_model_lock = threading.Lock()
_tts_client = None
_tts_lock = threading.Lock()
_argos_lock = threading.Lock()
_argos_ready = set()
logger = logging.getLogger("dub_laj.translation")



def _run(command):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode:
        raise RuntimeError((result.stderr or "Media processing failed")[-2500:])
    return result.stdout.strip()


def _whisper():
    global _model
    with _model_lock:
        if _model is None:
            name = os.getenv("WHISPER_MODEL", "tiny")
            _model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=2, num_workers=1)
        return _model


def _translate(text, source, progress=None):
    """Translate locally with free Argos models; log model setup and fail clearly."""
    def report(message):
        logger.info(message)
        if progress:
            progress(message)
    if not text or source == "tr":
        return text

    source_code = (source or "").strip().lower()
    if not source_code or source_code in ("auto", "unknown"):
        raise RuntimeError("Kaynak dil algılanamadı; çeviri başlatılamadı.")

    # Argos' built-in sentence splitter can fetch extra data on first use.
    # MINISBD keeps this deployment lightweight and predictable.
    os.environ.setdefault("ARGOS_CHUNK_TYPE", "MINISBD")

    with _argos_lock:
        try:
            # Bound DNS/socket waits so a dead model mirror cannot leave a job
            # apparently running forever. Argos uses Python's standard networking.
            socket.setdefaulttimeout(int(os.getenv("ARGOS_SOCKET_TIMEOUT", "45")))
            report(f"Argos: checking installed language models; source={source_code}, target=tr")
            import argostranslate.package
            import argostranslate.translate

            installed = argostranslate.translate.get_installed_languages()
            installed_codes = {language.code for language in installed}
            available = None

            def has_route(from_code, to_code):
                source_lang = next((x for x in installed if x.code == from_code), None)
                target_lang = next((x for x in installed if x.code == to_code), None)
                if not source_lang or not target_lang:
                    return False
                try:
                    return source_lang.get_translation(target_lang) is not None
                except Exception:
                    return False

            if source_code not in installed_codes or "tr" not in installed_codes or not has_route(source_code, "tr"):
                report("Argos: downloading the free model catalogue")
                available = argostranslate.package.get_available_packages()
                report(f"Argos: catalogue received ({len(available)} packages)")
                pairs = {(p.from_code, p.to_code): p for p in available}
                needed = []
                if (source_code, "tr") in pairs:
                    needed.append(pairs[(source_code, "tr")])
                else:
                    if (source_code, "en") in pairs:
                        needed.append(pairs[(source_code, "en")])
                    if ("en", "tr") in pairs:
                        needed.append(pairs[("en", "tr")])
                if not needed:
                    raise RuntimeError(
                        f"Argos ücretsiz model kataloğunda {source_code} → tr veya İngilizce üzerinden çeviri modeli bulunamadı."
                    )
                for package in needed:
                    report(f"Argos: preparing model {package.from_code} -> {package.to_code}; download starting")
                    if not any(
                        item.from_code == package.from_code
                        and item.to_code == package.to_code
                        and item.package_version == package.package_version
                        for item in argostranslate.package.get_installed_packages()
                    ):
                        downloaded = package.download()
                        report(f"Argos: model download complete ({package.from_code} -> {package.to_code}); installing")
                        argostranslate.package.install_from_path(downloaded)
                        report(f"Argos: model installed ({package.from_code} -> {package.to_code})")

            installed = argostranslate.translate.get_installed_languages()
            source_lang = next((x for x in installed if x.code == source_code), None)
            target_lang = next((x for x in installed if x.code == "tr"), None)
            if not source_lang or not target_lang:
                raise RuntimeError(f"Argos {source_code} veya Türkçe dil modelini yükleyemedi.")
            route = source_lang.get_translation(target_lang)
            if route is None:
                raise RuntimeError(f"Argos {source_code} → Türkçe çeviri yolu oluşturamadı.")

            report(f"Argos: translating text ({len(text)} characters)")
            translated = route.translate(text).strip()
            report("Argos: translation finished")
            if not translated:
                raise RuntimeError("Argos boş çeviri sonucu döndürdü.")
            _argos_ready.add(source_code)
            return translated
        except Exception as exc:
            logger.exception("Argos translation/model setup failed")
            raise RuntimeError(
                "Ücretsiz çevrimdışı çeviri motoru hazırlanamadı: "
                + str(exc)[:500]
                + ". İlk kullanımda dil modeli indirilmesi için sunucunun internete erişmesi gerekir."
            ) from exc


def _mfcc_feature(samples, sample_rate):
    # Lightweight MFCC-like voice fingerprint using NumPy only (no Torch).
    samples = np.asarray(samples, dtype=np.float32)
    if samples.size < int(sample_rate * 0.18):
        return None
    frame_len = int(sample_rate * 0.025)
    hop = int(sample_rate * 0.010)
    if frame_len <= 0 or samples.size < frame_len:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(samples, frame_len)[::hop]
    frames = frames * np.hamming(frame_len).astype(np.float32)
    spectrum = np.abs(np.fft.rfft(frames, n=512, axis=1)) ** 2
    # 24 triangular mel filters.
    def hz_to_mel(hz):
        return 2595.0 * np.log10(1.0 + hz / 700.0)
    def mel_to_hz(mel):
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)
    mel_points = np.linspace(hz_to_mel(80), hz_to_mel(sample_rate / 2), 26)
    # rfft(..., n=512) returns 257 bins indexed 0..256. The previous
    # 513-based conversion could produce indices beyond that array and crash
    # while assigning a triangular filter (e.g. shape (28,) into (18,)).
    bins = np.floor(512 * mel_to_hz(mel_points) / sample_rate).astype(int)
    bins = np.clip(bins, 0, 256)
    energies = []
    for i in range(24):
        left, center, right = (int(v) for v in bins[i:i + 3])
        filt = np.zeros(257, dtype=np.float32)
        if center > left:
            width = center - left
            filt[left:center] = np.arange(width, dtype=np.float32) / width
        if right > center:
            width = right - center
            filt[center:right] = np.arange(width, 0, -1, dtype=np.float32) / width
        energies.append(np.log(np.maximum(spectrum @ filt, 1e-8)))
    log_mel = np.stack(energies, axis=1)
    n = np.arange(24, dtype=np.float32)
    coeffs = np.cos((np.pi / 24.0) * (n[:, None] + 0.5) * np.arange(13, dtype=np.float32)[None, :])
    mfcc = log_mel @ coeffs
    # Mean and standard deviation reduce sensitivity to phonetic content.
    feature = np.concatenate([mfcc.mean(axis=0), mfcc.std(axis=0)])
    norm = np.linalg.norm(feature)
    return feature / max(float(norm), 1e-8)


def _diarize(audio_path, segments):
    # Free, offline, CPU-only speaker clustering. No token, Torch, or hosted API.
    with wave.open(str(audio_path), "rb") as wav:
        channels = wav.getnchannels()
        sample_rate = wav.getframerate()
        raw = wav.readframes(wav.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    features = []
    valid_indices = []
    for index, segment in enumerate(segments):
        left = max(0, int(segment["start"] * sample_rate))
        right = min(len(samples), int(segment["end"] * sample_rate))
        feature = _mfcc_feature(samples[left:right], sample_rate)
        if feature is not None:
            # Keep every speaker embedding the same length. Short/long utterance
            # feature vectors can otherwise make np.stack fail with a broadcast
            # error (for example shape (28,) versus shape (18,)).
            feature = np.asarray(feature, dtype=np.float32).reshape(-1)
            target_size = 26
            if feature.size < target_size:
                feature = np.pad(feature, (0, target_size - feature.size))
            elif feature.size > target_size:
                feature = feature[:target_size]
            norm = float(np.linalg.norm(feature))
            feature = feature / max(norm, 1e-8)
            features.append(feature)
            valid_indices.append(index)
    if len(features) < 2:
        for segment in segments:
            segment["speaker"] = "speaker_1"
            segment["voice"] = os.getenv("TTS_SPEAKER_1_VOICE", "female_2")
        return 1
    matrix = np.stack(features)
    # Deterministic two-cluster k-means, initialized by the most dissimilar pair.
    similarity = matrix @ matrix.T
    np.fill_diagonal(similarity, 1.0)
    first, second = np.unravel_index(np.argmin(similarity), similarity.shape)
    centers = np.stack([matrix[first], matrix[second]])
    labels = np.zeros(len(matrix), dtype=np.int32)
    for _ in range(20):
        distances = ((matrix[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
        new_labels = distances.argmin(axis=1)
        if np.array_equal(labels, new_labels):
            break
        labels = new_labels
        for cluster in (0, 1):
            members = matrix[labels == cluster]
            if len(members):
                centers[cluster] = members.mean(axis=0)
                centers[cluster] /= max(float(np.linalg.norm(centers[cluster])), 1e-8)
    counts = np.bincount(labels, minlength=2)
    # Avoid inventing a second speaker when clustering collapses to one group.
    speaker_count = 2 if int(counts.min()) > 0 else 1
    voices = [
        os.getenv("TTS_SPEAKER_1_VOICE", "female_2"),
        os.getenv("TTS_SPEAKER_2_VOICE", "male_1")
    ]
    for segment in segments:
        segment["speaker"] = "speaker_1"
        segment["voice"] = voices[0]
    for idx, label in zip(valid_indices, labels):
        cluster = int(label) if speaker_count == 2 else 0
        segments[idx]["speaker"] = f"speaker_{cluster + 1}"
        segments[idx]["voice"] = voices[cluster]
    return speaker_count

def _tts():
    global _tts_client
    with _tts_lock:
        if _tts_client is None:
            space = os.getenv("TTS_SPACE_ID", "wite-tech/pocket-tts-turkish")
            _tts_client = Client(space)
        return _tts_client


def _tts_file(text, output_path, voice=None):
    client = _tts()
    api = client.view_api(return_format="dict")
    endpoints = api.get("named_endpoints", {}) if isinstance(api, dict) else {}
    endpoint = next((name for name, spec in endpoints.items()
                     if any(word in name.lower() for word in ("synth", "generat", "predict", "tts"))
                     and (not spec.get("parameters") or len(spec["parameters"]) == 3)), None)
    if endpoint is None:
        endpoint = next((name for name, spec in endpoints.items()
                         if len(spec.get("parameters", [])) == 3), None)
    if endpoint is None:
        raise RuntimeError("Pocket TTS Space API uç noktası bulunamadı.")
    selected_voice = voice or os.getenv("TTS_DEFAULT_VOICE", "female_2")
    result = client.predict(text, selected_voice, "neutral", api_name=endpoint)
    item = result[0] if isinstance(result, (list, tuple)) else result
    if isinstance(item, dict):
        local_path = item.get("path")
        remote_url = item.get("url")
    elif isinstance(item, str):
        local_path = item if Path(item).is_file() else None
        remote_url = item if item.startswith("http") else None
    else:
        local_path = getattr(item, "path", None)
        remote_url = getattr(item, "url", None)
    if local_path and Path(local_path).is_file():
        shutil.copyfile(local_path, output_path)
    elif remote_url:
        response = requests.get(remote_url, timeout=120)
        response.raise_for_status()
        Path(output_path).write_bytes(response.content)
    else:
        raise RuntimeError("Türkçe ses motoru indirilebilir bir ses dosyası döndürmedi.")


def _media_duration(path):
    value = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ])
    try:
        return max(0.01, float(value))
    except (TypeError, ValueError):
        raise RuntimeError(f"Ses süresi okunamadı: {path.name}")


def _atempo_chain(factor):
    # FFmpeg atempo accepts factors from 0.5 to 2.0. Split extreme ratios safely.
    filters = []
    while factor > 2.0:
        filters.append("atempo=2.0")
        factor /= 2.0
    while factor < 0.5:
        filters.append("atempo=0.5")
        factor /= 0.5
    filters.append(f"atempo={factor:.6f}")
    return ",".join(filters)


def process_video(source_video: Path, work_dir: Path, update):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("Sunucuda FFmpeg/FFprobe kurulu değil.")
    extracted = work_dir / "original-audio.wav"
    _run(["ffmpeg", "-y", "-i", str(source_video), "-vn", "-ac", "1", "-ar", "16000", str(extracted)])
    update("speech_recognition", 12, "Videodaki konuşmalar algılanıyor…")
    model = _whisper()
    segments, info = model.transcribe(str(extracted), beam_size=1, vad_filter=True, condition_on_previous_text=False)
    speech = [{"start": max(0.0, float(s.start)), "end": max(float(s.end), float(s.start) + 0.25),
               "text": s.text.strip()} for s in segments if s.text and s.text.strip()]
    if not speech:
        raise RuntimeError("Videoda dublaj yapılabilecek konuşma algılanamadı.")
    source_language = info.language or "auto"
    update("speaker_diarization", 22, "Konuşmacılar birbirinden ayrılıyor…")
    speaker_count = _diarize(extracted, speech)
    update("translation", 30, f"{speaker_count} konuşmacı algılandı ({source_language}). Türkçeye çevriliyor…")
    translated = []
    for index, segment in enumerate(speech):
        update("translation", 30 + int(20 * index / len(speech)),
               f"Konuşma {index + 1}/{len(speech)} Türkçeye çevriliyor…")
        text = _translate(segment["text"], source_language, lambda detail: update("translation", 30 + int(20 * index / len(speech)), detail))
        translated.append({**segment, "translated": text})
        update("translation", 30 + int(20 * (index + 1) / len(speech)),
               f"Çeviri tamamlandı… {index + 1}/{len(speech)}")
    update("voice_generation", 52, "Türkçe yapay zekâ dublajı üretiliyor…")
    audio_files = []
    for index, segment in enumerate(translated):
        audio_path = work_dir / f"speech-{index:04d}.wav"
        _tts_file(segment["translated"], audio_path, segment["voice"])
        # Time-stretch the generated line toward the original speech window.
        # This reduces drift when Turkish translation is longer/shorter than the source.
        source_window = max(0.35, float(segment["end"]) - float(segment["start"]))
        generated_duration = _media_duration(audio_path)
        speed_factor = generated_duration / source_window
        if abs(speed_factor - 1.0) >= 0.025:
            fitted_path = work_dir / f"fitted-{index:04d}.wav"
            tempo = _atempo_chain(speed_factor)
            _run(["ffmpeg", "-y", "-i", str(audio_path), "-vn",
                  "-af", tempo, "-acodec", "pcm_s16le", str(fitted_path)])
            audio_path = fitted_path
        offset_ms = int(os.getenv("DUB_AUDIO_OFFSET_MS", "120"))
        audio_files.append((audio_path, max(0, int(segment["start"] * 1000) + offset_ms)))
        update("voice_generation", 52 + int(32 * (index + 1) / len(translated)),
               f"Türkçe sesler hazırlanıyor… {index + 1}/{len(translated)}")
    update("audio_video_mix", 88, "Sesler orijinal konuşma zamanlarına yerleştiriliyor…")
    inputs = ["-i", str(source_video)]
    for path, _ in audio_files:
        inputs += ["-i", str(path)]
    filters = []
    mix_labels = []
    for i, (_, start_ms) in enumerate(audio_files, start=1):
        label = f"d{i}"
        filters.append(f"[{i}:a]adelay={start_ms}|{start_ms},volume=1.0[{label}]")
        mix_labels.append(f"[{label}]")
    # Mute the source audio completely: it contains the original foreign dialogue
    # and was leaking underneath the Turkish dub. Only synthesized Turkish speech
    # is mixed into the exported video.
    filters.append("".join(mix_labels) + f"amix=inputs={len(mix_labels)}:duration=longest:dropout_transition=0[aout]")
    # Build the Turkish-only soundtrack as a separate WAV first. This makes it
    # impossible for any source audio stream (including secondary language tracks)
    # to leak into the final MP4.
    turkish_mix = work_dir / "turkish-only.wav"
    mix_command = ["ffmpeg", "-y"] + inputs + [
        "-filter_complex", ";".join(filters),
        "-map", "[aout]", "-vn", "-ac", "2", "-ar", "48000",
        "-c:a", "pcm_s16le", str(turkish_mix)
    ]
    _run(mix_command)
    if not turkish_mix.is_file() or turkish_mix.stat().st_size == 0:
        raise RuntimeError("Türkçe dublaj ses dosyası oluşturulamadı.")

    # Mux the silent video stream with exactly one audio stream: Turkish dubbing.
    silent_video = work_dir / "video-without-audio.mp4"
    _run([
        "ffmpeg", "-y", "-i", str(source_video),
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-c:v", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
        str(silent_video)
    ])
    output = work_dir / "dub-laj-turkce.mp4"
    _run([
        "ffmpeg", "-y", "-i", str(silent_video), "-i", str(turkish_mix),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart", "-shortest", str(output)
    ])
    # Verify that the exported file contains exactly one audio stream.
    audio_streams = _run([
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index", "-of", "csv=p=0", str(output)
    ]).splitlines()
    if len([item for item in audio_streams if item.strip()]) != 1:
        raise RuntimeError("Son videoda tam olarak bir Türkçe ses kanalı bulunmalı; dışa aktarma doğrulaması başarısız.")
    if not output.is_file():
        raise RuntimeError("Dublajlı MP4 oluşturulamadı.")
    update("completed", 100, "Otomatik Türkçe dublaj tamamlandı.")
    return output, {"source_language": source_language, "segments": len(translated), "speakers": speaker_count}
