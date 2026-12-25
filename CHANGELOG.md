# Changelog

All notable changes to **PeakExe for Android** are documented in this file.

## [1.2.0] - 2026-12-25

### Fixed
- **YouTube download & "The page needs to be reloaded" error (`PX-833458-CD43` / `PX-114584-1F08`):**
  - Updated `studio/media.py` on Android to prioritize mobile/embedded YouTube clients (`android_vr`, `android_sdkless`, `ios`, `tv_embedded`, plus `android_vr_nocookie` fallback) instead of JS-challenge web clients.
  - Preserved per-stream `http_headers` across `_extract_streams()` and `download_audio_range()` via `_ffmpeg_headers_args()` so direct CDN segment fetches succeed cleanly.
- **Audio & subtitle sync / lag fixes:**
  - Normalized cut media timestamps in `studio/media.py` using `setpts=PTS-STARTPTS` / `asetpts=PTS-STARTPTS` and `-avoid_negative_ts make_zero`.
  - Added 20ms voiced PCM cross-correlation (`_best_lag`, up to ±2.5s) in `studio/transcribe.py` to lock subtitle word timings to actual speech.
  - Fixed chunk window slicing (`shift <= w["s"] < b_sec`) in `studio/jobs.py` and replaced static-dropping `:first_pts=0` with `asetpts=PTS-STARTPTS,aresample=async=1` in `studio/render.py`.
- **Background clipping & screen-off reliability (Android 12 / MIUI):**
  - Added `WifiLock` (`WIFI_MODE_FULL_LOW_LATENCY` / `WIFI_MODE_FULL_HIGH_PERF`), wake-lock renewal, and `START_STICKY` in `PeakCutService.kt`.
  - Added `ThreadPoolExecutor(1)` sequential clip rendering and notification progress updates (`android_bridge.update_notification`) on Android to prevent memory spikes and thermal kills.
  - Added `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` prompt banners and **Settings → Updates & App → Background clipping & battery** shortcuts so Xiaomi/MIUI devices keep clipping when switching apps or locking the screen.
- **WebView lag & jank removal:**
  - Removed GPU-heavy `backdrop-filter: blur(...)` overlays (including in Clip Studio), throttled UI redraw loops (`LIVE_T`, `S.prog`, `vtlLeft`), paused `stuWire()` `requestAnimationFrame` and 15s polling when `document.hidden`, and slowed background polling timers to keep all Android devices responsive.

### Added
- **In-App GitHub Updater & Smart Reminders (DataFlow-style):**
  - Added GitHub Actions `latest` rolling release workflow generating `latest-update.json` with auto-incrementing `versionCode`, certificate SHA-256 track matching (`signed` vs `debug`), and commit-derived changelog bullets.
  - Added streaming APK download inside the update sheet (`MainActivity.downloadAndInstallApk`) with live MB/percentage progress bar, cancellation, ZIP header + SHA-256 verification, `REQUEST_INSTALL_PACKAGES` permission handoff, `FileProvider` (`cache/updates/`) in-place installer launch, and persistent snooze reminders (`Later` 12h, `Tomorrow`, `In 3 days`, `Next week`, `Skip`) in **Settings → Updates & App**.
- **PeakCut Upstream Core Features (Optimized for Android):**
  - **Auto Style (`auto`) + Auto Music:** Smart AI style matching (`studio/autostyle.py`) paired automatically with `music_mode = "auto"` prioritizing user tracks added via Music/Sources.
  - **Clip Studio (`studio` view & `studio/clipstudio.py`):** Post-editor with text layers, color looks, zoom/shake/flash/speed effects, CC0 sound/music library (`app/src/main/assets/library/`), crop, and caption editing.
  - **All-in-One Connected Apps:** Added **Zernio** multi-platform connection & sync alongside direct OAuth flows (`YouTube`, `Instagram`, `TikTok`, `X`, `LinkedIn`, `Threads`) routed cleanly through Android's external browser + `__peakexeOAuthDone`, plus TikTok Direct vs Inbox Draft posting options.
  - **More Creator Tools:** **Tell AI** prompt inputs, **Quick Trim** range selector, **Clip It Yourself** scrubber, **Live Timeline + Pause AI**, **50 max clips per video**, **Rising now** home feed, and **Storage auto-cleanup** (`keep_hours`).
- **One-Tap Telegram Feedback & Bug Reporting (`@om_n_15`):**
  - Tapping **Send feedback**, **Report to `@om_n_15`**, toast **Report**, or **Report this problem** automatically copies formatted error/device diagnostics to the clipboard and opens Telegram chat `https://t.me/om_n_15`.

### Changed
- Bumped `versionName` to `"1.2.0"` (`app/build.gradle.kts` & `studio/pxlog.py`).
- Bundled additional CC0 display fonts (`app/src/main/assets/fonts/`) and built-in Studio audio packs (`app/src/main/assets/library/`).

---

## [1.1.0] - 2026-12-25

### Fixed
- **Black screen & startup hangs:**
  - Added light `windowBackground` (`#FAF8F5`) in `themes.xml` and WebView surface background in `MainActivity.kt`.
  - Added `onRenderProcessGone` auto-recovery and main-frame `onReceivedError` retry so WebView memory kills or connection races do not leave a black screen.
  - Made the external Google Fonts stylesheet non-blocking in `assets/web/index.html` so slow or offline connections never stall initial render.
  - Fixed `boot_error.txt` deletion race between `MainActivity` and `PeakCutService`, added `started` state reset on failure + `onStartCommand` restart guard, and added `ServiceCompat.startForeground` with `FOREGROUND_SERVICE_TYPE_DATA_SYNC`.
  - Cached bundled asset extraction in `PeakCutService` by app version for faster warm launches.
- **Cold-start video share (`video/*`):** Trigger `uploadSharedVideo()` once `127.0.0.1:8765` finishes loading on launch.
- **Background render survival:** Renew `PARTIAL_WAKE_LOCK` during status updates and keep `PeakCutService` alive if swiped from recents.
- **Missing `tzdata` (`Asia/Kolkata` boot crash):** Added `tzdata` to Chaquopy `pip` dependencies in `app/build.gradle.kts`.
- **FFmpeg `crop=0` failure:** Validated source dimensions and clamped `gw`/`gh` (`>= 2`) in `studio/render.py`.
- **AI & YouTube reliability:** Added multi-model + HTTP `5xx` fallback in `studio/ai.py` and improved YouTube route/format fallbacks in `studio/media.py`.
- **Stale view fallback:** Fallback unknown/removed view routes to `overview` in `assets/web/index.html`.

### Changed
- **Optimized for Android:** Removed excluded desktop/server UI flows (`Uploads 1` / `Uploads 2`) and kept build lean and general (zero personal keys, handles, or server configs).
- **CI & Signing:** Added `.github/workflows/android-release.yml` using Maven Central `dev.ffmpegkit-maintained:ffmpeg-kit-full-gpl:8.1.9`, signed `assembleRelease`, `apksigner` verification, `SHA256SUMS.txt`, and tagged GitHub Releases.
