"""Cloud word-level speech-to-text for Android (accurate, fast, zero 480 MB local model).

Primary:  Groq Whisper (`whisper-large-v3-turbo`) with `timestamp_granularities[]=word`.
Fallback: Gemini Audio (`generateContent`) using compressed OGG + 30s chunks + RMS voice-activity alignment.
"""
import base64
import io
import json
import math
import os
import tempfile
import time
import wave
from pathlib import Path

import httpx

from . import ai, android_bridge, pxlog

DEFAULT_LANG = "auto"
REMOTE = ""


def model_ready(lang: str = DEFAULT_LANG) -> bool:
    return True


def unload(lang: str) -> bool:
    return True


def _wav_bytes(samples) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(samples.tobytes() if hasattr(samples, "tobytes") else bytes(samples))
    return buf.getvalue()


def _compress_for_gemini(wav_data: bytes) -> tuple[bytes, str]:
    """Compress WAV -> 24kbps OGG/Opus via FFmpegBridge when on Android."""
    if not android_bridge.is_android():
        return wav_data, "audio/wav"
    try:
        with tempfile.TemporaryDirectory(prefix="pxstt_") as tmp:
            w_p = Path(tmp) / "a.wav"
            o_p = Path(tmp) / "a.ogg"
            w_p.write_bytes(wav_data)
            rc, _ = android_bridge.run_ffmpeg(
                ["ffmpeg", "-y", "-v", "error", "-i", str(w_p),
                 "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(o_p)]
            )
            if rc == 0 and o_p.is_file() and o_p.stat().st_size > 200:
                return o_p.read_bytes(), "audio/ogg"
    except Exception:
        pass
    return wav_data, "audio/wav"


def _groq_key() -> str:
    k = os.environ.get("PEAKCUT_GROQ_KEY", "").strip()
    if k:
        return k
    try:
        cfg = ai.current()
        if (cfg.get("provider") or "").lower() == "groq" and ai.key():
            return ai.key()
        return (cfg.get("groq_key") or "").strip()
    except Exception:
        return ""


def _clean_words(items: list, offset_s: float, chunk_dur: float) -> list[dict]:
    out = []
    prev_s = 0.0
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        w = str(item.get("w") or item.get("word") or "").strip()
        if not w:
            continue
        try:
            s_rel = max(prev_s, min(chunk_dur, float(item.get("s") if "s" in item else item.get("start") or 0)))
            e_rel = max(s_rel + 0.06, min(chunk_dur + 0.1, float(item.get("e") if "e" in item else item.get("end") or (s_rel + 0.15))))
        except (TypeError, ValueError):
            continue
        prev_s = s_rel
        out.append({"w": w, "s": round(s_rel, 3), "e": round(e_rel, 3)})
    return out


def _align_to_speech(words: list[dict], samples, offset_s: float, chunk_dur: float) -> list[dict]:
    """Align LLM-guessed word timestamps to actual 50ms speech energy boundaries to eliminate caption lag."""
    if not words:
        return []
    n_samples = len(samples)
    hop = 800  # 50ms at 16kHz
    n_frames = n_samples // hop
    if n_frames < 4:
        return [dict(w, s=round(w["s"] + offset_s, 3), e=round(w["e"] + offset_s, 3)) for w in words]

    rms = []
    for i in range(n_frames):
        base = i * hop
        sq = sum(samples[base + j] * samples[base + j] for j in range(0, hop, 4)) * 4.0
        rms.append(math.sqrt(sq / hop))
    sorted_rms = sorted(rms)
    noise = sorted_rms[max(0, int(len(sorted_rms) * 0.2))]
    thresh = max(180.0, noise * 2.4)

    voiced = [i for i, v in enumerate(rms) if v >= thresh]
    if voiced:
        v_start = voiced[0] * 0.05
        v_end = min(chunk_dur, (voiced[-1] + 1) * 0.05)
        w_start = words[0]["s"]
        w_end = words[-1]["e"]
        w_span = max(0.2, w_end - w_start)
        v_span = max(0.2, v_end - v_start)
        # Snap LLM transcript onto actual voiced audio [v_start, v_end] to prevent drift
        if abs(w_start - v_start) > 0.15 or abs(w_end - v_end) > 0.20:
            scale = v_span / w_span
            aligned = []
            for w in words:
                ns = max(0.0, v_start + (w["s"] - w_start) * scale)
                ne = max(ns + 0.06, min(chunk_dur, v_start + (w["e"] - w_start) * scale))
                aligned.append({"w": w["w"], "s": round(ns + offset_s, 3), "e": round(ne + offset_s, 3)})
            return aligned
    return [dict(w, s=round(w["s"] + offset_s, 3), e=round(w["e"] + offset_s, 3)) for w in words]


def _transcribe_groq(wav_data: bytes, offset_s: float, chunk_dur: float, lang: str, key: str) -> list[dict]:
    files = {"file": ("clip.wav", wav_data, "audio/wav")}
    data = [
        ("model", "whisper-large-v3-turbo"),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "word"),
    ]
    if lang and lang not in ("auto", ""):
        data.append(("language", lang))
    if lang == "hi":
        data.append(("prompt", "Transcribe Hindi/Hinglish speech cleanly in natural Roman Hinglish + English words."))
    r = httpx.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {key}"},
        data=data,
        files=files,
        timeout=90,
    )
    if r.status_code != 200:
        pxlog.log("error", "stt", "groq_transcribe", "failed", api_provider="groq", http_status=r.status_code, error_msg=r.text[:300])
    r.raise_for_status()
    raw_words = _clean_words(r.json().get("words") or [], 0.0, chunk_dur)
    return [dict(w, s=round(w["s"] + offset_s, 3), e=round(w["e"] + offset_s, 3)) for w in raw_words]


def _transcribe_gemini(samples, wav_data: bytes, offset_s: float, chunk_dur: float, lang: str) -> list[dict]:
    key = ai.key()
    if not key:
        raise RuntimeError("Add your Gemini API key in Settings to transcribe speech.")
    model = (ai.models() or ["gemini-2.5-flash"])[0].strip()
    audio_bytes, mime = _compress_for_gemini(wav_data)
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    lang_note = (
        "Detect whether the audio is English or Hindi/Hinglish. "
        "For Hindi speech, write words cleanly in natural conversational Hinglish using Latin letters (e.g. 'kya', 'bhai', 'samajh') and keep English technical terms in English."
        if lang in ("auto", "hi", "")
        else f"Spoken language: {lang}."
    )
    prompt = (
        f"Transcribe every spoken word in this {chunk_dur:.1f}-second audio clip with exact start and end timestamps (in seconds from 0.00 to {chunk_dur:.1f}). "
        f"{lang_note} "
        'Return ONLY a JSON array: [{"w": "word", "s": 0.12, "e": 0.45}, ...]. '
        "Timestamps must strictly match when each word is spoken."
    )
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ]
        }],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    r = None
    for attempt in range(3):
        r = httpx.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": key},
            json=payload,
            timeout=120,
        )
        if r.status_code in (429, 503) and attempt < 2:
            time.sleep(1.5 * (attempt + 1))
            continue
        break
    if r.status_code != 200:
        pxlog.log("error", "stt", "gemini_transcribe", "failed", api_provider="gemini", http_status=r.status_code, error_msg=r.text[:300])
    r.raise_for_status()
    txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    try:
        items = json.loads(txt)
    except ValueError:
        items = ai._parse(txt)
    raw_words = _clean_words(items, 0.0, chunk_dur)
    return _align_to_speech(raw_words, samples, offset_s, chunk_dur)


def transcribe(audio, on_progress=None, lang: str = DEFAULT_LANG) -> list:
    """Transcribe 16 kHz mono int16 audio array into word-level [{w, s, e}] timestamps."""
    total_samples = len(audio)
    if total_samples < 1600:
        return []
    t0 = time.time()
    chunk_samples = 10 * 16000  # 10s chunks prevent progressive timestamp drift across a 30-60s clip
    gkey = _groq_key()
    words = []
    parts = max(1, (total_samples + chunk_samples - 1) // chunk_samples)
    for idx in range(parts):
        a = idx * chunk_samples
        b = min(total_samples, a + chunk_samples)
        chunk = audio[a:b]
        wav_data = _wav_bytes(chunk)
        off = a / 16000.0
        dur = (b - a) / 16000.0
        if gkey:
            try:
                words.extend(_transcribe_groq(wav_data, off, dur, lang, gkey))
            except Exception as e:
                pxlog.log("warn", "stt", "groq_fallback_gemini", "fallback", error_msg=str(e)[:200])
                words.extend(_transcribe_gemini(chunk, wav_data, off, dur, lang))
        else:
            words.extend(_transcribe_gemini(chunk, wav_data, off, dur, lang))
        if on_progress:
            on_progress((idx + 1) / parts)
    pxlog.log("info", "stt", "transcribe", "ok",
              duration_ms=int((time.time() - t0) * 1000),
              api_provider="groq" if gkey else "gemini",
              context={"lang": lang, "chunks": parts, "words": len(words)})
    return words
