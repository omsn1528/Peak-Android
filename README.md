<p align="center">
  <sub><b>PeakCut Unofficial Port</b></sub>
</p>

# PeakExe for Android

<p align="center">
  <strong>On-device AI short-clip creator for Android</strong><br>
  Powered by <b>FFmpegKit</b>, <b>Chaquopy (Python 3.11 + FastAPI)</b>, and a mobile-first WebView studio.<br>
  Bring your own AI key—clipping, captions, effects, and rendering all run locally on your phone.
</p>

<p align="center">
  <a href="https://github.com/omsn1528/PeakExe-Android/releases/latest">
    <img src="https://img.shields.io/github/v/release/omsn1528/PeakExe-Android?label=Latest%20Release&color=FF8B33&style=for-the-badge" alt="Latest Release">
  </a>
  <img src="https://img.shields.io/badge/Android-8.0%2B%20(API%2026)-0F8A57?style=for-the-badge&logo=android&logoColor=white" alt="Android 8.0+">
  <img src="https://img.shields.io/badge/Python-3.11%20%2B%20FastAPI-2A1A12?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.11 + FastAPI">
  <img src="https://img.shields.io/badge/FFmpegKit-arm64--v8a%20%7C%20armeabi--v7a-FF8B33?style=for-the-badge" alt="FFmpegKit arm64-v8a and armeabi-v7a">
</p>

<p align="center">
  <a href="https://t.me/om_n_15">
    <img src="https://img.shields.io/badge/Report%20a%20Problem-Message%20on%20Telegram%20(@om__n__15)-26A5E4?style=for-the-badge&logo=telegram&logoColor=white" alt="Report a Problem on Telegram">
  </a><br>
  <sub>Have an issue or bug? <a href="https://t.me/om_n_15"><b>Click here to open Telegram chat directly</b></a></sub>
</p>

---

## Screenshots

<table>
  <tr>
    <td align="center">
      <img src="docs/screenshots/home-clips.jpg" alt="PeakExe Home and Generated Clips" width="260"><br>
      <sub><b>All Videos &amp; Generated Clips</b> — Paste links or upload, score clips, preview &amp; post</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/create-clips.jpg" alt="PeakExe Clip Creation and Style Picker" width="260"><br>
      <sub><b>Make Clips &amp; Style Picker</b> — Clip count, duration, score threshold &amp; Auto style</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/settings.jpg" alt="PeakExe Settings Dashboard" width="260"><br>
      <sub><b>Settings</b> — AI keys, Connected Apps, Auto Style, Storage, Diagnostics &amp; Updates</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/connected-apps.jpg" alt="PeakExe Connected Apps and Zernio" width="260"><br>
      <sub><b>Connected Apps</b> — One-key Zernio publishing or direct OAuth per platform</sub>
    </td>
  </tr>
</table>

---

## Requirements

- **OS:** Android 8.0+ (API 26 or higher)
- **CPU Architecture:** **64-bit ARM (`arm64-v8a`)** *(recommended)* or **32-bit ARM (`armeabi-v7a`)** — download the matching APK from [Releases](https://github.com/omsn1528/PeakExe-Android/releases/latest)
- **Memory & Storage:** 3 GB+ RAM recommended, ~250 MB free internal storage (87 MB APK + extracted Python/FFmpeg runtime)
- **Permissions:** Allow **Install unknown apps** for your browser/file manager when sideloading, and set **Battery** to **Unrestricted** for background renders

---

## Quick Start & Usage Guide

### 1. Install & Allow Background Rendering
1. Download and install the latest signed APK from [**Releases**](https://github.com/omsn1528/PeakExe-Android/releases/latest).
2. Open **PeakExe** and grant **Storage / Media** and **Notification** permissions when prompted (used to save clips to `Movies/PeakExe` and show render progress).
3. **Set Battery Optimization to Unrestricted:** Android aggressively kills background Python/FFmpeg jobs during long renders. When prompted (or in Android **App Info → Battery**), select **Unrestricted**.
   > **Tip:** PeakExe's notification includes **OPEN** and **EXIT** buttons—tap **EXIT** anytime you're done to cleanly shut down the background service and free memory.

### 2. Add Your AI API Key & Select Models
1. Open the menu (`☰`) → **Settings → AI**.
2. Choose your AI provider (**Gemini**, **OpenAI**, **Groq**, **OpenRouter**, **xAI**, **Anthropic**, **Ollama**, or a custom OpenAI-compatible endpoint).
3. Paste your API key and save.
4. Select your preferred **Chat / Clipping Model** (e.g., `gemini-3.5-flash-lite`) and **Speech-to-Text (STT)** model so PeakExe can score viral moments and align captions accurately.

### 3. Configure Auto Style & Video Quality *(Optional)*
- **Auto Style (`Settings → Auto Style`):** Toggle whether Auto Style can use AI tokens, switch styles per clip, and automatically add **music**, **effects** (zoom punch, shake, flash, speed), and **SFX** (reactions, transitions, pops) where they fit.
- **Data Saver Quality:** Pick **480p**, **720p**, or **1080p** before downloading links to control bandwidth and storage usage.

### 4. Connect Social Accounts *(Optional)*
Open **Settings → Connected Apps** to publish directly from PeakExe:
- **Zernio (Recommended):** One API key connects **YouTube, Instagram, TikTok, X, LinkedIn, and Threads**.
- **Individual OAuth:** Connect **YouTube**, **Instagram**, **TikTok**, or **LinkedIn** directly via external browser OAuth.

### 5. Create, Edit & Export Clips
1. On the **Home** screen, paste a **YouTube, Twitch, or Kick** URL, share a video directly to PeakExe from another app, or tap **Upload** to pick a local video.
2. Choose **Auto style** (or tap to pick from 20+ caption & layout presets) and select your clipping mode (**Tell AI**, **Quick Trim**, **Clip It Yourself**, or **Rising now**).
3. Tap **Make clips**—PeakExe downloads, transcribes, frames 9:16 vertical video, and burns synced subtitles locally on your device.
4. Open any generated clip in **Clip Studio** to tweak text, effects, crop, or audio, or tap **Download / Post** to save to `Movies/PeakExe` or publish to Reels/Shorts/TikTok.

---

## Features

- **Clip from Links or Local Videos:** Supports YouTube, Twitch, Kick, Android `ACTION_SEND` (`text/plain` & `video/*`), and local uploads—with **Quick Trim**, **Tell AI**, **Clip It Yourself**, **Rising now**, and up to **50 clips per video**.
- **Intelligent Auto Style (`studio/autostyle.py`):** Automatically matches caption/layout styles, background music, effects (zoom punch, shake, flash, slow-mo, speed-up), and SFX—fully customizable under **Settings → Auto Style**.
- **Clip Studio:** Post-edit clips with text layers, color filters, timeline effects, built-in CC0 sound/music packs or your own audio, crop, and caption controls.
- **Bring Your Own AI Key:** Works with Gemini, OpenAI, Groq, OpenRouter, xAI, Anthropic, Ollama, and custom OpenAI-compatible endpoints—configured under **Settings → AI**.
- **On-Device 9:16 Rendering & Synced Captions:** Vertical framing, facecam/gameplay split layouts, bundled TTF fonts, MediaCodec/x264 encoding via `ffmpeg-kit-full-gpl`, and speech-locked subtitle alignment with clean cue expiry.
- **Multi-Platform Publishing:** Publish via **Zernio All-in-One** or direct OAuth (`YouTube`, `Instagram`, `TikTok`, `X`, `LinkedIn`, `Threads`) with custom daily slots and automatic storage cleanup (`keep_hours`).
- **Low-Overhead Foreground Service:** Runs in an Android `dataSync` foreground service (`START_NOT_STICKY`) with idle lock release and **OPEN / EXIT** notification actions for instant full shutdown.
- **Fast In-App Updater & Diagnostics:** Checks `latest-update.json` with SHA-256 verification, 256 KB buffered APK downloads, in-place `PackageInstaller.Session` installs, and one-tap diagnostic export to Telegram (`@om_n_15`).

---

## Architecture

- **Android Shell (`app/src/main/java/com/peakcut/app/`):**
  - `MainActivity.kt` — WebView host, `@JavascriptInterface` Android bridge (clipboard, external OAuth browser, battery optimization, buffered APK downloader & `PackageInstaller.Session` updater), intent sharing, and Telegram redirect
  - `PeakCutService.kt` — Foreground service (`START_NOT_STICKY`), Chaquopy bootstrap, versioned asset extraction (`fonts`, `web`, `library`), wake/Wi-Fi lock management, and `OPEN` / `EXIT` notification controls
  - `FFmpegBridge.kt` — Synchronous FFmpegKit/FFprobeKit bridge & font registration
  - `GallerySaver.kt` — MediaStore output saving (`Movies/PeakExe`, `Downloads/PeakExe`)
- **Embedded Backend (`app/src/main/python/studio/`):** Local FastAPI + SQLite server on `127.0.0.1:8765` (`ai.py`, `autostyle.py`, `media.py`, `render.py`, `transcribe.py`, `facecam.py`, `jobs.py`, `server.py`).
- **Web Dashboard & Media Assets (`app/src/main/assets/`):** Bundled single-page mobile UI (`web/`), typography (`fonts/`), and CC0 audio library (`library/`).

---

## Building & Releasing

- **Requirements:** JDK 17, Android SDK 34 (`minSdk 26`, `arm64-v8a`), Python 3.11 (for Chaquopy).
- **Debug APK:**
  ```bash
  ./gradlew assembleDebug
  ```
- **Signed Release APK & Rolling Auto-Updater (GitHub Actions):**
  Configure repository secrets `KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, and `KEY_PASSWORD`. The workflow computes an incrementing `-PciVersionCode`, verifies signatures with `apksigner`, generates `SHA256SUMS.txt` and `latest-update.json`, and publishes to the rolling `latest` release tag.

---

## Privacy

No API keys, tokens, cookies, or personal accounts are bundled. All user credentials, OAuth tokens, and media stay locally on your device.
