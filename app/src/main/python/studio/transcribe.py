"""Cloud word-level speech-to-text for Android with multi-island voiced-energy alignment."""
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


def _compress_for_gemini(wav_data: bytes, allow_ffmpeg: bool = True) -> tuple[bytes, str]:
    if not allow_ffmpeg or not android_bridge.is_android():
        return wav_data, "audio/wav"
    try:
        with tempfile.TemporaryDirectory(prefix="pxstt_") as tmp:
            w_p = Path(tmp) / "a.wav"
            o_p = Path(tmp) / "a.ogg"
            w_p.write_bytes(wav_data)
            rc, _ = android_bridge.run_ffmpeg(
                ["ffmpeg", "-y", "-v", "error", "-i", str(w_p),
                 "-c:a", "libopus", "-b:a", "48k", "-application", "audio", str(o_p)]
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


MAX_WORD_DUR = 0.85


def _max_word_dur(word: str) -> float:
    return min(MAX_WORD_DUR, max(0.32, len(str(word or "")) * 0.095))


def _clean_words(items: list, offset_s: float, chunk_dur: float) -> list[dict]:
    out = []
    prev_s = 0.0
    prev_e = 0.0
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        w = str(item.get("w") or item.get("word") or "").strip()
        if not w:
            continue
        try:
            s_raw = float(item.get("s") if "s" in item else item.get("start") or 0)
            e_raw = float(item.get("e") if "e" in item else item.get("end") or (s_raw + 0.18))
        except (TypeError, ValueError):
            continue
        s_rel = max(prev_s, min(max(0.0, chunk_dur - 0.04), s_raw))
        if out and s_rel <= prev_s + 0.01:
            s_rel = min(max(0.0, chunk_dur - 0.04), max(prev_s + 0.04, prev_e))
        max_d = _max_word_dur(w)
        e_rel = max(s_rel + 0.06, min(chunk_dur, min(e_raw, s_rel + max_d)))
        prev_s, prev_e = s_rel, e_rel
        out.append({"w": w, "s": round(s_rel, 3), "e": round(e_rel, 3)})
    return out


def _cap_word_durations(words: list[dict], dur: float) -> list[dict]:
    out = []
    for w in words:
        s = max(0.0, min(max(0.0, dur - 0.05), float(w["s"])))
        e = max(s + 0.06, min(dur, min(float(w["e"]), s + _max_word_dur(w["w"]))))
        if out and s < out[-1]["e"]:
            out[-1]["e"] = round(max(out[-1]["s"] + 0.04, s), 3)
        out.append({"w": w["w"], "s": round(s, 3), "e": round(e, 3)})
    return out


def _speech_mask(samples, dur: float) -> tuple[list[bool], list[tuple[float, float]]]:
    """Build a 20ms (50 Hz) active-speech boolean mask and merged speech islands from 16 kHz PCM."""
    n_samples = len(samples) if samples is not None else 0
    hop = 320  # 20ms at 16 kHz
    n_frames = n_samples // hop
    if n_frames < 5:
        return [], []
    rms = []
    for i in range(n_frames):
        base = i * hop
        sq = sum(samples[base + j] * samples[base + j] for j in range(0, hop, 2)) * 2.0
        rms.append(math.sqrt(sq / hop))
    smooth = []
    for i in range(n_frames):
        lo, hi = max(0, i - 1), min(n_frames, i + 2)
        smooth.append(sum(rms[lo:hi]) / (hi - lo))
    srted = sorted(smooth)
    noise = srted[max(0, int(len(srted) * 0.20))]
    body = srted[max(0, int(len(srted) * 0.70))]
    peak = srted[max(0, int(len(srted) * 0.92))]
    if peak < 100.0:
        return [], []
    # Cap ref_speech against spike outliers so a single shout doesn't mask normal conversational speech
    ref_speech = max(body, min(peak, noise + (body - noise) * 2.2))
    thresh = max(130.0, noise * 2.2, noise + (ref_speech - noise) * 0.28)
    mask = [v >= thresh for v in smooth]
    raw = []
    in_seg, s0 = False, 0
    for i, active in enumerate(mask):
        if active and not in_seg:
            in_seg, s0 = True, i
        elif not active and in_seg:
            in_seg = False
            raw.append((max(0.0, s0 * 0.02 - 0.02), min(dur, i * 0.02 + 0.02)))
    if in_seg:
        raw.append((max(0.0, s0 * 0.02 - 0.02), min(dur, n_frames * 0.02)))
    if not raw:
        return mask, []
    merged = [raw[0]]
    for a, b in raw[1:]:
        if a - merged[-1][1] <= 0.15:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    islands = [(a, b) for a, b in merged if (b - a) >= 0.08]
    return mask, (islands or [(raw[0][0], raw[-1][1])])


def _speech_islands(samples, dur: float) -> list[tuple[float, float]]:
    return _speech_mask(samples, dur)[1]


def _best_lag(words: list[dict], mask: list[bool], dur: float, max_shift: float = 2.5) -> float:
    """Find global shift `dt` (in seconds) that aligns words onto voiced 20ms PCM frames."""
    n = len(mask)
    if n < 10 or not words:
        return 0.0
    w_bins = [False] * n
    for w in words:
        i0 = max(0, int(w["s"] * 50))
        i1 = min(n, max(i0 + 1, int(w["e"] * 50)))
        for idx in range(i0, i1):
            w_bins[idx] = True
    w_idx = [i for i, v in enumerate(w_bins) if v]
    if len(w_idx) < 3:
        return 0.0
    m_int = [1 if v else -1 for v in mask]
    base_score = sum(m_int[i] for i in w_idx)
    best_lag_bins, best_score = 0, base_score
    max_b = min(n - 1, int(max_shift * 50))
    for lag in range(-max_b, max_b + 1):
        sc = 0
        for i in w_idx:
            j = i + lag
            if 0 <= j < n:
                sc += m_int[j]
            else:
                sc -= 2
        # Slight regularization against huge jumps unless clearly better
        adj = sc - 0.03 * abs(lag)
        if adj > best_score:
            best_score, best_lag_bins = adj, lag
    if best_score - base_score < max(3.0, len(w_idx) * 0.12):
        return 0.0
    return best_lag_bins * 0.02


def _place_in_islands(words: list[dict], islands: list[tuple[float, float]]) -> list[dict]:
    """Distribute words proportionally across detected voiced speech islands so pauses stay empty and speech stays synced."""
    total_speech = sum(max(0.05, b - a) for a, b in islands)
    if total_speech <= 0.1 or not words:
        return words
    weights = [max(2.0, len(w["w"]) + 1.0) for w in words]
    total_w = sum(weights)

    def map_pos(frac: float) -> float:
        target = max(0.0, min(total_speech, frac * total_speech))
        acc = 0.0
        for a, b in islands:
            span = max(0.05, b - a)
            if acc + span >= target - 1e-6:
                return a + (target - acc)
            acc += span
        return islands[-1][1]

    out, acc_w = [], 0.0
    for idx, w in enumerate(words):
        t0 = map_pos(acc_w / total_w)
        acc_w += weights[idx]
        max_d = min(0.75, max(0.26, len(w["w"]) * 0.09))
        t1 = max(t0 + 0.06, min(t0 + max_d, map_pos(acc_w / total_w)))
        out.append({"w": w["w"], "s": t0, "e": t1})
    return out


def _snap_window(words: list[dict], samples, dur: float) -> list[dict]:
    """Align words within one local audio window (<=18s) onto voiced 20ms PCM speech islands without destroying real pauses."""
    if not words:
        return []
    words = _cap_word_durations(words, dur)
    mask, islands = _speech_mask(samples, dur)
    if not islands:
        return words
    n_mask = len(mask)
    lag = _best_lag(words, mask, dur, max_shift=1.2)
    if abs(lag) >= 0.04 and n_mask:
        shifted = [
            {
                "w": w["w"],
                "s": max(0.0, min(dur - 0.06, w["s"] + lag)),
                "e": max(0.06, min(dur, w["e"] + lag)),
            }
            for w in words
        ]
        s_hits = sum(1 for w in shifted if mask[min(n_mask - 1, max(0, int(((w["s"] + w["e"]) * 0.5) * 50)))])
        o_hits = sum(1 for w in words if mask[min(n_mask - 1, max(0, int(((w["s"] + w["e"]) * 0.5) * 50)))])
        if s_hits > o_hits:
            words = shifted
    words = _cap_word_durations(words, dur)
    v_start, v_end = islands[0][0], islands[-1][1]
    w_start, w_end = words[0]["s"], words[-1]["e"]
    hits = sum(1 for w in words if any(a - 0.14 <= w["s"] <= b + 0.08 for a, b in islands))
    mid_hits = sum(1 for w in words if mask[min(n_mask - 1, max(0, int(((w["s"] + w["e"]) * 0.5) * 50)))]) if n_mask else hits
    good_ratio = hits / max(1, len(words))
    mid_ratio = mid_hits / max(1, len(words))
    shift_err = max(abs(w_start - v_start), abs(w_end - v_end))
    # Never overwrite valid provider timestamps with uniform _place_in_islands() distribution
    # on music/SFX or intro/tail clips; only synthesize spread timings if input is degenerate.
    if good_ratio >= 0.70 and mid_ratio >= 0.62:
        if shift_err > 0.08 and abs(w_start - v_start) <= 0.90 and abs(w_end - v_end) <= 0.90:
            w_span = max(0.2, w_end - w_start)
            v_span = max(0.2, v_end - v_start)
            scale = max(0.75, min(1.30, v_span / w_span))
            aligned = []
            for w in words:
                ns = max(0.0, v_start + (w["s"] - w_start) * scale)
                ne = max(ns + 0.06, min(dur, v_start + (w["e"] - w_start) * scale))
                aligned.append({"w": w["w"], "s": ns, "e": ne})
            return _cap_word_durations(aligned, dur)
        return words
    if len(words) >= 2 and (w_end - w_start) < max(0.15, len(words) * 0.05):
        return _place_in_islands(words, islands)
    return words


def snap_words_to_audio(words: list[dict], samples, offset_s: float = 0.0, chunk_dur: float | None = None) -> list[dict]:
    """Align word timestamps against 16 kHz PCM speech energy islands (windowed for long clips) to eliminate audio/subtitle lag."""
    if not words:
        return []
    dur = chunk_dur if chunk_dur is not None else max(0.2, len(samples) / 16000.0)
    if dur <= 16.0 or len(words) < 8 or samples is None or len(samples) < 1600:
        snapped = _snap_window(words, samples, dur)
        return [dict(w, s=round(w["s"] + offset_s, 3), e=round(w["e"] + offset_s, 3)) for w in snapped]
    # Split long clips (~40-90s) into ~12s local windows on natural gaps so progressive drift cannot accumulate
    win_start = 0.0
    i = 0
    out = []
    n = len(words)
    while i < n:
        target_end = min(dur, win_start + 12.0)
        if target_end >= dur - 2.0:
            j = n
            win_end = dur
        else:
            j = i
            while j < n and words[j]["s"] < target_end:
                j += 1
            best_k, best_gap = j, -1.0
            for k in range(max(i + 1, j - 4), min(n, j + 4)):
                gap = words[k]["s"] - words[k - 1]["e"]
                if gap > best_gap:
                    best_gap, best_k = gap, k
            j = best_k if best_k > i else min(n, i + 1)
            win_end = min(dur, max(words[j - 1]["e"] + 0.12, (words[j - 1]["e"] + words[j]["s"]) * 0.5) if j < n else dur)
        a_smp = max(0, int(win_start * 16000))
        b_smp = min(len(samples), int(win_end * 16000))
        sub_dur = max(0.2, (b_smp - a_smp) / 16000.0)
        sub_words = [
            {"w": w["w"], "s": max(0.0, min(sub_dur - 0.06, w["s"] - win_start)), "e": max(0.06, min(sub_dur, w["e"] - win_start))}
            for w in words[i:j]
        ]
        snapped = _snap_window(sub_words, samples[a_smp:b_smp], sub_dur)
        for w in snapped:
            s_abs = max((out[-1]["e"] - offset_s) if out else 0.0, w["s"] + win_start)
            e_abs = max(s_abs + 0.05, w["e"] + win_start)
            out.append({"w": w["w"], "s": round(s_abs + offset_s, 3), "e": round(e_abs + offset_s, 3)})
        i = j
        win_start = win_end
    return out


def _align_to_speech(words: list[dict], samples, offset_s: float, chunk_dur: float) -> list[dict]:
    return snap_words_to_audio(words, samples, offset_s=offset_s, chunk_dur=chunk_dur)


def _transcribe_groq(samples, wav_data: bytes, offset_s: float, chunk_dur: float, lang: str, key: str) -> list[dict]:
    files = {"file": ("clip.wav", wav_data, "audio/wav")}
    # Use a dict (not list[tuple]) because httpx's multipart encoder crashes on
    # list-of-tuples when combined with files=.
    data: dict[str, object] = {
        "model": "whisper-large-v3-turbo",
        "response_format": "verbose_json",
        "timestamp_granularities[]": "word",
        "temperature": "0",
    }
    if lang and lang not in ("auto", ""):
        data["language"] = lang
    if lang == "hi":
        data["prompt"] = "Transcribe Hindi/Hinglish speech cleanly in natural Roman Hinglish + English words."
    r = None
    for attempt in (1, 2):
        try:
            with httpx.Client(http2=False, timeout=ai._http_timeout(30.0)) as client:
                r = client.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}", "Connection": "close"},
                    data=data,
                    files=files,
                )
            break
        except httpx.TransportError as e:
            if attempt == 2:
                raise
            pxlog.log("info", "stt", "groq_retry_disconnect", "retry", api_provider="groq", error_msg=str(e)[:160])
            time.sleep(0.5)
    if r is None:
        raise RuntimeError("Groq transcription returned no response.")
    if r.status_code == 429:
        ra = r.headers.get("retry-after")
        try:
            wait = min(5.0, max(0.0, float(ra))) if ra else 0.0
        except (TypeError, ValueError):
            wait = 0.0
        pxlog.log("warn", "stt", "groq_rate_limited", "fallback", api_provider="groq", http_status=429,
                  error_msg=f"retry-after={ra or 'none'} — falling back to Gemini")
        if wait > 0:
            time.sleep(wait)
    elif r.status_code != 200:
        pxlog.log("error", "stt", "groq_transcribe", "failed", api_provider="groq", http_status=r.status_code, error_msg=r.text[:300])
    r.raise_for_status()
    raw_words = _clean_words(r.json().get("words") or [], 0.0, chunk_dur)
    return snap_words_to_audio(raw_words, samples, offset_s=offset_s, chunk_dur=chunk_dur)


def _transcribe_gemini(samples, wav_data: bytes, offset_s: float, chunk_dur: float, lang: str, allow_ffmpeg: bool = True) -> list[dict]:
    key = ai.key()
    if not key:
        raise RuntimeError("Add your Gemini API key in Settings to transcribe speech.")
    model = (ai.models() or [ai.GEMINI_DEFAULT_MODEL])[0].strip() or ai.GEMINI_DEFAULT_MODEL
    audio_bytes, mime = _compress_for_gemini(wav_data, allow_ffmpeg=allow_ffmpeg)
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    lang_note = (
        "Detect whether the audio is English or Hindi/Hinglish. "
        "CRITICAL SPELLING RULE: Write ALL English words (including everyday words like 'week', 'very', 'wait', 'video', 'work', 'first') in standard dictionary English spelling — NEVER phonetic misspellings like 'veek', 'vait', 'ebiliti', or 'phokas'. "
        "For Hindi words, use natural conversational Hinglish in Latin letters (e.g. 'kya', 'bhai', 'nahi', 'samajh')."
        if lang in ("auto", "hi", "")
        else (
            f"Spoken language: {lang}. "
            "CRITICAL SPELLING RULE: Write ALL English words (including everyday words like 'week', 'very', 'wait', 'video', 'work', 'first') in standard dictionary English spelling — NEVER phonetic misspellings like 'veek', 'vait', 'ebiliti', or 'phokas'."
        )
    )
    prompt = (
        f"Transcribe every spoken word verbatim in this {chunk_dur:.1f}-second audio clip with exact start and end timestamps (in seconds from 0.00 to {chunk_dur:.1f}). "
        f"{lang_note} "
        'Return ONLY a JSON array: [{"w": "word", "s": 0.12, "e": 0.45}, ...]. '
        "Timestamps must strictly match when each word is spoken (tight onset, no trailing lag on fast Hindi/Hinglish phrases)."
    )
    plain_payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ]
        }],
        "generationConfig": {"temperature": 0.0},
    }
    payload = {
        "contents": plain_payload["contents"],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }
    r = None
    tried: set[str] = set()
    cur = model
    used_plain = False
    max_attempts = len(ai.gemini_fallback_chain(cur)) + 2
    req_timeout = ai._http_timeout(30.0)
    for attempt in range(max_attempts):
        if ai.is_model_cooling(cur):
            fb = ai.next_gemini_fallback(cur, tried)
            if fb and not ai.is_model_cooling(fb):
                cur = fb
                continue
        tried.add(ai._gem(cur))
        use_plain = False
        try:
            r = httpx.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{ai._gem(cur)}:generateContent",
                params={"key": key},
                json=payload,
                timeout=req_timeout,
            )
            if r.status_code in (400, 422) and not ai._is_api_key_error(r.text):
                # Models like gemini-3.5-transcribe reject responseMimeType: "application/json".
                r = httpx.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{ai._gem(cur)}:generateContent",
                    params={"key": key},
                    json=plain_payload,
                    timeout=req_timeout,
                )
                use_plain = True
        except httpx.TransportError as e_net:
            ai.mark_model_cooldown(cur)
            fb = ai.next_gemini_fallback(cur, tried)
            if fb:
                pxlog.log("warn", "stt", "gemini_timeout_fallback", "fallback", api_provider="gemini",
                          error_msg=f"{type(e_net).__name__}: {ai._gem(cur)} -> {fb}",
                          context={"from": ai._gem(cur), "to": fb})
                cur = fb
                continue
            raise
        if r.status_code in (429, 503):
            wait = ai.asked_wait(r)
            ai.mark_model_cooldown(cur, max(ai.MODEL_COOLDOWN_SECONDS, float(wait)) if wait is not None else ai.MODEL_COOLDOWN_SECONDS)
        should_fb = (
            (r.status_code == 404 and ai._is_model_unavailable(r.text))
            or r.status_code in (429, 503)
            or (r.status_code in (400, 422) and not ai._is_api_key_error(r.text))
        )
        if should_fb:
            fb = ai.next_gemini_fallback(cur, tried)
            if fb:
                if r.status_code in (429, 503):
                    wait = ai.asked_wait(r)
                    time.sleep(min(float(wait), 3.0) if wait is not None else 1.5)
                pxlog.log("info", "stt", "gemini_model_fallback", "fallback", api_provider="gemini",
                          http_status=r.status_code, error_msg=f"{r.status_code}: {ai._gem(cur)} -> {fb}",
                          context={"from": ai._gem(cur), "to": fb})
                cur = fb
                continue
            if r.status_code in (429, 503) and attempt < max_attempts - 1:
                time.sleep(min(1.5 * (attempt + 1), 4.5))
                continue
        used_plain = use_plain
        break
    if r.status_code != 200:
        pxlog.log("error", "stt", "gemini_transcribe", "failed", api_provider="gemini", http_status=r.status_code, error_msg=r.text[:300])
    r.raise_for_status()
    txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    if used_plain:
        items = ai._parse(txt)
    else:
        try:
            items = json.loads(txt)
        except ValueError:
            items = ai._parse(txt)
    raw_words = _clean_words(items, 0.0, chunk_dur)
    return snap_words_to_audio(raw_words, samples, offset_s=offset_s, chunk_dur=chunk_dur)


def _find_split_sample(audio, target: int, min_pos: int, max_pos: int) -> int:
    """Find the quietest 100ms window around target so chunks never slice mid-word."""
    win = 1600  # 100ms at 16 kHz
    step = 400  # 25ms stride
    lo = max(min_pos, target - 24000)
    hi = min(max_pos - win, target + 24000)
    if lo >= hi:
        return max(min_pos, min(max_pos, target))
    best_pos, best_e = target, None
    for pos in range(lo, hi, step):
        e = sum(abs(audio[pos + j]) for j in range(0, win, 8))
        if best_e is None or e < best_e:
            best_e, best_pos = e, pos + win // 2
    return best_pos


def _max_word_gap(words: list[dict], chunk_dur: float, offset_s: float = 0.0) -> float:
    """Return the largest silent/missing gap (in seconds) within a transcribed chunk."""
    if not words or chunk_dur < 6.0:
        return 0.0
    prev = offset_s
    max_g = 0.0
    for w in words:
        s = float(w.get("s", prev))
        e = float(w.get("e", s))
        if s - prev > max_g:
            max_g = s - prev
        if e > prev:
            prev = e
    end_t = offset_s + chunk_dur
    if end_t - prev > max_g:
        max_g = end_t - prev
    return max_g


def _chunk_looks_incomplete(words: list[dict], dur: float, offset_s: float = 0.0) -> bool:
    """True if a >=8s chunk has suspiciously few words or a large missing middle/tail gap."""
    if dur < 8.0:
        return False
    if len(words) < max(3, int(dur * 0.9)):
        return True
    return _max_word_gap(words, dur, offset_s) > 4.5


def _groq_transcript_is_clean(words: list[dict], dur: float, offset_s: float = 0.0) -> bool:
    """True when Groq already returned a clean, well-paced transcript so a redundant Gemini retry can be skipped."""
    if dur < 8.0:
        return True
    if not words:
        return False
    wps = len(words) / max(1.0, dur)
    gap = _max_word_gap(words, dur, offset_s)
    if wps >= 0.85 and gap <= 5.5:
        return True
    if wps >= 0.65 and gap <= 3.5:
        return True
    return False


def transcribe(audio, on_progress=None, lang: str = DEFAULT_LANG, network_only: bool = False) -> list:
    """Transcribe 16 kHz mono int16 audio array into word-level [{w, s, e}] timestamps.
    When `network_only=True`, skips local FFmpeg audio compression so it can overlap safely with an active render."""
    total_samples = len(audio)
    if total_samples < 1600:
        return []
    t0 = time.time()
    gkey = _groq_key()
    chunk_samples = (40 if gkey else 18) * 16000
    cuts = [0]
    while cuts[-1] + chunk_samples + 4 * 16000 < total_samples:
        nxt = _find_split_sample(audio, cuts[-1] + chunk_samples, cuts[-1] + 6 * 16000, total_samples - 2 * 16000)
        if nxt <= cuts[-1] + 1600:
            nxt = min(total_samples, cuts[-1] + chunk_samples)
        cuts.append(nxt)
    cuts.append(total_samples)
    parts = len(cuts) - 1
    words = []
    used_groq = 0
    used_gemini = 0
    allow_ffmpeg = not network_only
    for idx in range(parts):
        a, b = cuts[idx], cuts[idx + 1]
        chunk = audio[a:b]
        wav_data = _wav_bytes(chunk)
        off = a / 16000.0
        dur = (b - a) / 16000.0
        if gkey:
            try:
                got_c = _transcribe_groq(chunk, wav_data, off, dur, lang, gkey)
                used_groq += 1
                # Guard against Groq silently dropping middle/tail stretches, while skipping redundant retries on clean chunks.
                if not _groq_transcript_is_clean(got_c, dur, off) and _chunk_looks_incomplete(got_c, dur, off) and ai.can_hear():
                    try:
                        g_gap = _max_word_gap(got_c, dur, off)
                        retry_c = _transcribe_gemini(chunk, wav_data, off, dur, lang, allow_ffmpeg=allow_ffmpeg)
                        r_gap = _max_word_gap(retry_c, dur, off)
                        if len(retry_c) > len(got_c) or (len(retry_c) >= len(got_c) * 0.8 and r_gap + 1.5 < g_gap):
                            pxlog.log("info", "stt", "groq_gap_retry_gemini", "fallback", api_provider="gemini",
                                      context={"chunk": idx + 1, "groq_n": len(got_c), "gem_n": len(retry_c),
                                               "groq_gap_s": round(g_gap, 2), "gem_gap_s": round(r_gap, 2)})
                            got_c = retry_c
                            used_gemini += 1
                            used_groq = max(0, used_groq - 1)
                    except Exception:
                        pass
                words.extend(got_c)
            except Exception as e:
                pxlog.log("warn", "stt", "groq_fallback_gemini", "fallback", api_provider="gemini", error_msg=str(e)[:200])
                got_c = _transcribe_gemini(chunk, wav_data, off, dur, lang, allow_ffmpeg=allow_ffmpeg)
                used_gemini += 1
                words.extend(got_c)
        else:
            got_c = _transcribe_gemini(chunk, wav_data, off, dur, lang, allow_ffmpeg=allow_ffmpeg)
            used_gemini += 1
            # Chunk-density & gap guard: retry once if a >=8s Gemini chunk misses words or leaves a >4.5s hole.
            if _chunk_looks_incomplete(got_c, dur, off):
                try:
                    g_gap = _max_word_gap(got_c, dur, off)
                    retry_c = _transcribe_gemini(chunk, wav_data, off, dur, lang, allow_ffmpeg=allow_ffmpeg)
                    r_gap = _max_word_gap(retry_c, dur, off)
                    if len(retry_c) > len(got_c) or (len(retry_c) >= len(got_c) * 0.8 and r_gap + 1.5 < g_gap):
                        pxlog.log("info", "stt", "gemini_chunk_retry_ok", "ok",
                                  context={"chunk": idx + 1, "before": len(got_c), "after": len(retry_c),
                                           "gap_before_s": round(g_gap, 2), "gap_after_s": round(r_gap, 2)})
                        got_c = retry_c
                except Exception:
                    pass
            words.extend(got_c)
        if on_progress:
            on_progress((idx + 1) / parts)
    actual_provider = (
        "groq+gemini" if (used_groq and used_gemini)
        else "groq" if used_groq
        else "gemini" if used_gemini
        else ("groq" if gkey else "gemini")
    )
    pxlog.log("info", "stt", "transcribe", "ok",
              duration_ms=int((time.time() - t0) * 1000),
              api_provider=actual_provider,
              context={"lang": lang, "chunks": parts, "words": len(words),
                       "groq_chunks": used_groq, "gemini_chunks": used_gemini})
    return words
