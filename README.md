# PeakExe for Android

An on-device Android short-clip creator powered by **FFmpegKit**, **Chaquopy (Python 3.11 + FastAPI)**, and a mobile-optimized WebView dashboard. Bring your own AI API key and optional platform/Zernio credentials—clipping, editing, and rendering run locally on your phone.

## Features
- **Clip from links or phone videos:** Paste a supported video URL or share/pick a video directly from Android (`ACTION_SEND` `text/plain` & `video/*`), with **Quick Trim**, **Tell AI**, **Clip It Yourself**, **Rising now**, and up to **50 clips per video**.
- **Auto Style + Auto Music:** Let PeakExe match caption/layout styles automatically (`studio/autostyle.py`) and pair background tracks (`music_mode = "auto"`), prioritizing your own music added under **Settings → Music**.
- **Clip Studio:** Post-edit clips with text layers, color filters, zoom/shake/flash/speed effects, built-in CC0 sound/music packs or your own audio, crop, and caption controls.
- **Bring your own AI key:** Supports Gemini, OpenAI, Groq, OpenRouter, xAI, Anthropic, Ollama, or custom OpenAI-compatible endpoints—configured in-app under **Settings → AI**.
- **On-device 9:16 rendering & synced captions:** Vertical framing, facecam/gameplay layouts, bundled TTF fonts, MediaCodec/x264 encoding via `ffmpeg-kit-full-gpl`, and 20ms PCM speech-locked subtitle alignment.
- **Multi-platform publishing:** Connect via **Zernio All-in-One** or direct OAuth (`YouTube`, `Instagram`, `TikTok` Direct & Drafts, `X`, `LinkedIn`, `Threads`) with Android external browser handoff, custom daily slots, and storage auto-cleanup (`keep_hours`).
- **Background resilience:** Runs inside an Android foreground service (`dataSync`, `START_STICKY`) with wake/Wi-Fi lock renewal, sequential Android rendering, and in-app Unrestricted Battery settings prompts.
- **In-app GitHub updates & Telegram feedback:** Automatic & manual update checks against `latest-update.json` with SHA-256 verification, smart reminder snooze options, in-place APK installer handoff, and one-tap diagnostic copy to Telegram (`@om_n_15`).

## Architecture
- **Android Shell (`app/src/main/java/com/peakcut/app/`):**
  - `MainActivity.kt` — WebView host, `@JavascriptInterface` Android bridge (clipboard, external OAuth browser, battery optimization, APK downloader/installer), intent sharing, and crash/retry recovery
  - `PeakCutService.kt` — Foreground service (`START_STICKY`), Chaquopy bootstrap, versioned asset extraction (`fonts`, `web`, `library`), wake-lock & Wi-Fi lock renewal
  - `FFmpegBridge.kt` — Synchronous FFmpegKit/FFprobeKit bridge & font registration
  - `GallerySaver.kt` — MediaStore output saving (`Movies/PeakExe`, `Downloads/PeakExe`)
- **Embedded Backend (`app/src/main/python/studio/`):** Local FastAPI + SQLite server on `127.0.0.1:8765`.
- **Web Dashboard & Media Assets (`app/src/main/assets/`):** Bundled single-page UI (`web/`), typography (`fonts/`), and CC0 audio library (`library/`).

## Building & Releasing
- **Requirements:** JDK 17, Android SDK 34 (`minSdk 26`, `arm64-v8a`), Python 3.11 (for Chaquopy).
- **Debug APK:**
  ```bash
  ./gradlew assembleDebug
  ```
- **Signed Release APK & Rolling Auto-Updater (GitHub Actions):**
  Set repository secrets `KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, and `KEY_PASSWORD`. Workflow builds compute an incrementing `-PciVersionCode`, verify signatures with `apksigner`, generate `SHA256SUMS.txt` and `latest-update.json`, and publish to the rolling `latest` release tag.

## Privacy
No API keys, tokens, cookies, or personal accounts are bundled. All user credentials and media stay on the user's device.
