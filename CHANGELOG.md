# Changelog

All notable changes to **PeakExe for Android** are documented in this file.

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
