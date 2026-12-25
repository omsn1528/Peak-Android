# PeakExe for Android

An on-device Android short-clip creator powered by **FFmpegKit**, **Chaquopy (Python 3.11 + FastAPI)**, and a lightweight local WebView dashboard. Bring your own AI API key and optional YouTube credentials—everything runs locally on your phone with no external backend required.

## Features
- **Clip from links or phone videos:** Paste a supported video URL or share/pick a video directly from Android (`ACTION_SEND` `text/plain` & `video/*`).
- **Bring your own AI key:** Supports Gemini, OpenAI, Groq, OpenRouter, xAI, Anthropic, Ollama, or custom OpenAI-compatible endpoints—configured in-app under **Settings → AI**.
- **On-device 9:16 rendering:** Vertical framing, facecam/gameplay crop layouts, custom TTF fonts, and MediaCodec/x264 encoding via `ffmpeg-kit-full-gpl`.
- **Save & share:** Exports finished shorts directly to `Movies/PeakExe/` and includes quick sharing to Instagram/YouTube.
- **Background resilience:** Runs inside an Android foreground service (`dataSync`) with wake-lock renewal so renders continue even if you switch apps.

## Architecture
- **Android Shell (`app/src/main/java/com/peakcut/app/`):**
  - `MainActivity.kt` — WebView host, intent/OAuth/download handlers, renderer crash & retry recovery
  - `PeakCutService.kt` — Foreground service, Chaquopy bootstrap, versioned asset extraction, wake-lock renewal
  - `FFmpegBridge.kt` — Synchronous FFmpegKit/FFprobeKit bridge & font registration
  - `GallerySaver.kt` — MediaStore output saving (`Movies/PeakExe`, `Downloads/PeakExe`)
- **Embedded Backend (`app/src/main/python/studio/`):** Local FastAPI + SQLite server on `127.0.0.1:8765`.
- **Web Dashboard (`app/src/main/assets/web/`):** Bundled HTML/JS/CSS frontend.

## Building & Releasing
- **Requirements:** JDK 17, Android SDK 34 (`minSdk 26`, `arm64-v8a`), Python 3.11 (for Chaquopy).
- **Debug APK:**
  ```bash
  ./gradlew assembleDebug
  ```
- **Signed Release APK (GitHub Actions):**
  Set repository secrets `KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, and `KEY_PASSWORD`, then push a `v*` tag (e.g., `v1.1.0`) to build, verify with `apksigner`, generate `SHA256SUMS.txt`, and publish the GitHub Release.

## Privacy
No API keys, tokens, cookies, or personal accounts are bundled. All user credentials and media stay on the user's device.
