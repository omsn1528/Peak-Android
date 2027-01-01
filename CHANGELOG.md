# Changelog

All notable changes to **PeakExe for Android** are documented in this file.

## [1.4.5] - 2027-01-01

### Fixed
- **Reopen 500 & Dynamic Asset/Font Resolution:** Resolved `WEB_DIR` dynamically across `android_entry.py`, `config.py`, and `server.py` (fixes reopen HTTP 500 `13e10e63e0`) and added dynamic font fallback to `Poppins-ExtraBold.ttf` in `render.py`.
- **Database IntegrityError Guards:** Added `sa.exc.IntegrityError` race-condition guards with safe re-query in `auth.py` for both `local_user()` and `mark_verified()` (`email_ok.user_id`).
- **Faster Gemini Failover:** Retired deprecated `gemini-2.5-flash` / `gemini-2.0-flash` models (fixes HTTP 404), kept `gemini-2.5-flash-lite` as default, and tightened failover timeouts (`connect 8s`, `read 15s`, `write 15s`, `pool 8s`, `90s` cooldown).
- **Recovery & Diagnostics:** Added HTML 500 recovery page, OTA web fallback, `Python.isStarted` guard, `pxlog.py` `error_id` safety check, and dynamic `APP_VERSION` (`1.4.5-android`).

### UI & UX
- **Header Logo & Mobile Layout:** Restored transparent PeakExe dark-sidebar header logo assets (`peakexe-logo-dark.png` / `.webp`), fixed Campaigns mobile 1-column grid, and fixed topbar tab wrapping.

### Release Assets
- `PeakExe-latest-v1.4.5-64bit-arm64-v8a.apk` (new 64-bit public release)
- `PeakExe-v1.4.5-32bit-armeabi-v7a.apk` (new 32-bit public release)
- `PeakExe-v1.4.4-64bit-arm64-v8a.apk` (retained for compatibility)

---

## [1.4.4] - 2026-12-29

### Added
- **Composer 2.0 & 4-Step Progress Cards:** Redesigned clip workspace, live 4-step progress tracking, bottom-sheet clip cards, and Pause/Resume/Cancel.
- **Clip Speed (`1.1x` Default):** Added `0.8x`–`1.5x` speed stepper with FFmpeg speed pass, Auto Recommended label, and cleaner controls.
- **Mobile-First Connected Apps & Instagram OAuth:** Rebuilt 7 social cards with HTTPS OAuth, `Paste code URL`, auto-copy, and browser handoff.
- **Hinglish Default & Synced Headings:** Set Hinglish (`rom`) as default caption language and synced clip headings alongside captions.

### Fixed
- **Caption Gap & Spelling Accuracy:** Fixed Groq STT multipart crash, added Gemini gap retry (`> 4.5s`), and preserved clean AI Hinglish spellings.
- **YouTube Route & TLS Hardening:** Prioritized `android_vr` → `ios` → `tv_simply` with persisted route memory, `10 MiB` chunks, and IPv4 fallback.
- **Gemini Fallback & Modal Navigation:** Switched to GA 2.5/2.0 Flash fallbacks, fixed modal `Connect` navigation, and added `100` AI calls cap.
- **Downgrade Guard & OTA Cache Fix:** Blocked lower-semver APK downgrade prompts and keyed WebView cache clearing to `versionCode + applied_ota`.

### UI & UX
- **Composer 2.0 & Coming Soon Pages:** Added `step`/`thumb_url` progress card backend, Coming Soon UI for Home/Discover/Campaigns, and Add-by-hand polish.
- **Connected Apps Redesign:** Rebuilt YouTube, Instagram, TikTok, X, LinkedIn, Threads, and Zernio cards (`40–42px` buttons, stacked URL rows, zero overflow).
- **Selection Bar & Speed Controls:** Redesigned Android `#selbar`, removed redundant `End` job button and `Remember` toggles, and polished `Auto Style`.
- **Settings, Navigation & Updater UI:** Fixed modal `Connect` closing open dialogs before Settings, restored Settings scroll/route state, and added `updVerCmp` guard.

### Backend & Release
- **Instagram OAuth & Browser Handoff:** Forced `https://127.0.0.1:8765/oauth/instagram/callback` redirect URI with `CATEGORY_BROWSABLE` `openInBrowser` helper.
- **STT, Headings & Zernio Fixes:** Fixed Groq multipart warnings, `< 0.9 w/s` gap retry, heading angle, `bulk_post` counts, Zernio, and Backup/Restore.
- **Pre-Build Stability & Test Workflow:** Split pre-build timeouts, fixed asset handling, synced `test-apk` `versionCode`, and added `_is_newer_apk()` guard.
- **Repo Rename & Launch Site:** Renamed repository references to `omsn1528/PeakExe-Android`, added v1.4.4 README screenshots, and launched GitHub Pages.

---

## [1.4.3] - 2026-12-28

### Added
- **Full Upload Lifecycle Logging (`posting.py`, `accounts.py`, `zernio.py`):** Logs `posting.start`, `posting.done`, `posting.retry`, `posting.failed`, `youtube.upload_start`, `zernio_submitted`, `zernio_done`, `zernio_failed`, and `zernio_poll_error` to **Logs & Diagnostics**.
- **Upgraded Schedule Tab Cards & Live Status (`index.html`):** Color-coded left border & status banner (green/amber/blue/red/gray), `Direct`/`Zernio` badge, live spinner, `Try N/3`, metadata footer (`Platform · visibility · Video ID · Updated time`), error box, and 4s auto-refresh while active.
- **Groq Key Setup Guide & Direct Browser Button (`index.html`):** Added 3-step inline setup guide and **`Get Free Groq Key ↗`** button (`https://console.groq.com/keys`) under **Settings → AI → Caption Key (Groq Whisper)**.

### Fixed
- **Background Upload `NoUser` Crash (`posting.py`):** Fixed eager `ctx.uid()` evaluation inside `_run()` and `_worker()` that threw `NoUser` every 3s and blocked all Direct YouTube & Zernio uploads. Added `_owner_uid()` (`auth.local_user().id` / `u_local`) backfill in `_ensure_loaded()` and removed eager `ctx.uid()` in `remove()`.
- **Schedule Tab `Post now`, `Retry` & `Cancel` Buttons (`index.html`, `posting.py`):** Added missing `pnow` click handler, added button disable + error handling + toast feedback on all actions, and updated `last_event` / `pxlog` entries.
- **Direct YouTube & Zernio Timeout Fixes (`accounts.py`, `zernio.py`):** Replaced flat `timeout=900` with `httpx.Timeout(connect=30, read=120, write=120, pool=30)`, lowered Zernio `WAIT_MAX` `50h → 6h`, surfaced polling errors, and reset stuck `posting` items with no `remote_id` on restart.
- **Cleaner Diagnostics & Accurate Version Header (`media.py`, `ai.py`, `transcribe.py`, `PeakCutService.kt`, `pxlog.py`, `android-release.yml`):** Downgraded auto-recovered `yt-dlp`/503 fallback notices from `WARN` → `INFO`, set `PEAKEXE_VERSION` from `pkgInfo.versionName`, and raised changelog bullet cap `160 → 400` chars.

---

## [1.4.2] - 2026-12-28

### Added
- **Groq Whisper Caption Key:** Separate free `gsk_...` key for `whisper-large-v3-turbo` true acoustic word timestamps (~30–80 ms accuracy, 1–2s per clip) while keeping Gemini as main AI. Atomic `save_groq_key()` (never wipes or exposes raw key; shows `has_groq_key` + last 4 chars).
- **Dual AI Model Picker:** Separate Primary + Fallback dropdowns (auto-excluding the Primary model so two distinct models stay configured).
- **Zero-Copy Local Video Reuse:** Links directly to readable device video paths (`POST /api/upload/local`) with lazy media permissions, external-file delete protection, and scoped-storage fallback via `cacheDir/picked_videos/`.
- **In-App & Splash Version Badges:** Live installed version shown on every page header and startup splash (reflecting OTA patches).
- **OTA Popup Changelog & Roadmap Card:** `ota_notes` → `otaChangelog` support for future minor OTA popups, plus a **"Coming soon in PeakExe"** roadmap card under **Settings → Send Feedback** (live clipping, trending/all streams, streamer finder, campaigns, PeakCut 2.0 UI port).

### Fixed
- **Critical OTA Data-Path Isolation Bug:** Set all `PEAKCUT_*` env vars before importing `studio.*` and added `config.py` `ota_parent` fallback so keys, clips, and logs stay in `filesDir/data/` across OTA updates.
- **Caption Sync, Flicker & Tail Fade:** 40s Groq chunks, `429 retry-after` Gemini fallback, `< 0.9 words/sec` Gemini chunk-density retry guard (`≥ 8s`), short-gap bridge (`≤ 0.65s`), 1-word orphan rebalance, strict `s <= w["s"] < e` filter, exact `areverse` tail fade, and `stt.caption_trace` diagnostics.
- **Complete Clip & Video Storage Deletion:** *"Also delete its clips"* wipes the full job dir + staged `cacheDir/picked_videos/` copy (never external gallery files); card/modal delete removes all sidecars (`mp4`, `jpg`, `jpeg`, `png`, `webp`, `ass`, `json`, `srt`, `vtt`, `part`, `*.src.*`).
- **WebView Upload Fallback:** Fixed silent no-op uploads when Scoped Storage blocks direct paths by streaming `content://` URIs in Kotlin.

---

## [1.4.1] - 2026-12-27

### Fixed
- **Critical OTA Data-Path Isolation Bug (`PeakCutService.kt`, `config.py`):** Fixed `flushOtaLogs()` importing `studio.pxlog` → `studio.config` *before* `android_entry.start()` set `PEAKCUT_DATA`, which made `DATA_DIR` resolve to an empty `filesDir/ota/data/` instead of `filesDir/data/` (hiding existing API keys, logs, and clips — **no data was deleted**). `PeakCutService` now sets all `PEAKCUT_*` env vars before importing any `studio.*` module, flushes OTA logs only after the server is ready, and `config.py` resolves `ROOT.parent / "data"` if ever imported from `ota/` without `PEAKCUT_DATA`.
- **Caption Timing, Flicker & Tail Fade (`render.py`, `brain.py`):** Bridged short caption gaps (`≤ 0.65s`, `GROUP_HOLD_PAD = 0.35s`) with zero overlap, rebalanced 1-word orphan groups, tightened pre-start filter to `s <= w["s"] < e`, replaced `afade=t=out` with sample-exact `areverse,afade=t=in:st=0:d=0.22,areverse`, and added `stt.caption_trace` diagnostics.

### Added
- **Dual Primary + Fallback AI Model Picker (`index.html`):** Dedicated Fallback dropdown automatically excluding the selected Primary model so two distinct models are always configured.

---

## [1.4.0] - 2026-12-27

### Added
- **Direct Zero-Copy Local Video Path Reuse (`MainActivity.kt`, `server.py`, `jobs.py`, `index.html`):** Picking a local video on Android now links directly to the existing readable device path via `POST /api/upload/local` instead of copying the entire file into app storage.
  - Resolves `file://`, `externalstorage.documents` (`primary:`), `downloads.documents` (`raw:` & numeric IDs), `media.documents` (`video:<id>` Gallery/Photos), and `MediaStore.Video.Media.DATA`.
  - Lazily requests `READ_MEDIA_VIDEO` (Android 13+) / `READ_EXTERNAL_STORAGE` (Android 8–12) only when picking a local video, with graceful fallback to the standard picker if scoped storage blocks direct read.
  - Marks `source.external = True`, skips `_remap()` on reload, keeps `_source_files()` strictly job-dir-only so `slim()`/`tidy`/delete can **never** remove the user's original video, and adds read-only `_sole_source(job)` so manual re-clip, `storyboard()`, and `kept()` work seamlessly.
  - Security guards on `/api/upload/local`: shared-storage prefix allowlist (`/storage/emulated/0/`, `/sdcard/`, `/storage/`), blocks `/data/` and app data dir, and enforces `MAX_UPLOAD_MB`.
- **In-App & Splash Version Badges (`index.html`, `MainActivity.kt`):** Every page header (`Home`, `All videos`, `Studio`, `Styles`, `Schedule`, `Settings`, etc.) and the startup splash (`Peak Exe v1.x.x / Starting engine…`) now show the live installed version (reflecting OTA patches automatically).

### Fixed
- **Local Video Upload Fallback (`MainActivity.kt`, `server.py`, `index.html`):** Fixed uploads silently doing nothing on Android WebView when Scoped Storage blocked direct path resolution (`$("#file").click()` inside `evaluateJavascript()` lacks a user gesture). Kotlin now streams the granted `content://` URI into `cacheDir/picked_videos/` on a background thread (`staged: true`) and sends it straight to `/api/upload/local` (which allowlists `PEAKCUT_CACHE_DIR/picked_videos/`). Fixed `drawAtt()` rendering `<video src="#t=1">` when `f.src` is empty.

---

## [1.3.0] - 2026-12-27

### Added
- **OTA Update Diagnostics & Cold Restart (`PeakCutService.kt`, `MainActivity.kt`):** Added full `ota.*` lifecycle logging (`apply_ok`, `apply_failed`, `boot_load_ota`, `boot_confirmed`, `boot_retry`, `boot_rollback`, `boot_cleared_newer_apk`) to both Logcat (`PeakExeOTA`) and **Logs & Diagnostics**, buffered until after `sys.path.insert` so OTA modules are never shadowed. Upgraded `restartApp()` to schedule a `+500ms` `AlarmManager` cold restart and `Process.killProcess()`.
- **Permanent Versioned Releases & OTA Archive (`android-release.yml`, `build-armeabi-v7a.yml`, `ota-patch.yml`):** Removed the old-release deletion loop so every APK release (`v1.3.0`, `v1.4.0`, …) is preserved alongside rolling `latest`, scoped `latest` asset cleanup to `PeakExe-*-64bit-*.apk` only, added `py_compile` + `node --check` pre-publish gates, defaulted `min_version_code` to `130`, and archived OTA zips to permanent `ota-v<ver>` tags.

### Fixed
- **Missing Logo & Empty-State Images (`server.py`, `PeakCutService.kt`, `MainActivity.kt`):** Added explicit `_BRAND_MIME` types (`.svg` → `image/svg+xml`, etc.), `_web_file()` OTA-first fallback for `/brand/*` and `/assets/*`, boot check for `brand/favicon.svg`, full `web/*` OTA extraction, and one-time `webView.clearCache(true)` on `versionCode` change (`last_cache_clear_code`).
- **OTA UI, Version Badge & Rollback (`index.html`, `updates.py`, `android_bridge.py`, `PeakCutService.kt`):** Fixed OTA-only updates being hidden when `has_update` was `false`, redesigned the OTA-only **Quick Patch** modal card (clean size/version/skip labels), exposed `otaVersion` from `peakexe_prefs` to stop repeat-offer loops, displayed `applied_ota` in the version badge (`v1.3.x · OTA`), fixed `otaMinCode` reading `current_code`, and replaced single-flag rollback with a 2-strike `ota_boot_fails` counter.
- **Caption Sync & Audio Cuts (`transcribe.py`, `brain.py`, `render.py`):** Stopped `_snap_window()` from overwriting real word timings with `_place_in_islands()` on music/SFX or intro/tail clips, stopped `brain.listen()` from double-snapping or discarding valid `local` Hindi words, moved `CAPTION_LEAD` (`0.05s`) subtraction after the start-word filter, and placed `afade` after `alimiter`.
- **`download.section` Retries & Stream Safety (`media.py`):** Added 2 automatic trim retries (`h264_mediacodec` → `libx264` → accurate post-input seek) with `-map 0:v:0 -map 0:a:0?` and `-ar 48000 -ac 2`, added optional audio mapping + `-shortest` to `split_merge`, removed leftover `android_sdkless`, and downgraded benign `yt-dlp` notices from `WARN` to `INFO`.

---

## [1.2.10] - 2026-12-27

### Added
- **OTA Hot-Patch System (`~150 KB` Updates):** Added `PeakCutService` `sys.path` + `PEAKCUT_OTA_WEB` loader with `baseVersionCode` auto-clear and crash-loop rollback, `MainActivity.downloadAndApplyOta()` + `restartApp()` with SHA-256 verification and atomic `ota_tmp/` → `ota/` swap, **Quick Patch** UI button (`index.html`, `updates.py`), and `.github/workflows/ota-patch.yml`.

### Fixed
- **Zoom Edge-Cropping & Audio Cuts (`render.py`):** Capped `zoom` layout height to ~1.15× over `fit` so landscape text cards aren't edge-cropped, filtered pre-start bleed-in caption words by midpoint, and added `0.14s`/`0.16s` `afade` in/out.
- **Lean YouTube Routes (`media.py`):** Removed dead `android_sdkless` and `mediaconnect` clients skipped by `yt-dlp 2026.12.12`.

---

## [1.2.9] - 2026-12-27

### Fixed
- **Caption Sync Drift (`transcribe.py`):** Fixed the double-`offset_s` compounding bug in `snap_words_to_audio()` on multi-window chunks and sized `max_attempts` from the full distinct fallback chain.
- **Distinct AI Fallback Chain (`ai.py`, `index.html`):** Added `gemini_fallback_chain()` + normalized `next_gemini_fallback()` so user-configured fallbacks run first, then `GEMINI_FALLBACK_MODELS`, never repeating the same model.
- **Cleaner Diagnostics & `WARN` Styling (`media.py`, `index.html`):** Deduplicated repetitive one-time `yt-dlp` notices per session, added `503: from -> to` messages on fallback cards, and styled `WARN` bodies in amber instead of bright red.
- **APK Download Guards (`MainActivity.kt`):** Deletes stale cached APKs immediately on SHA-256 mismatch and rejects incomplete downloads (`downloaded != total`).

---

## [1.2.8] - 2026-12-27

### Added
- **DataFlow Companion App Page:** Added **Settings → Track Data Usage** with DataFlow's vector logo, verified feature cards (daily & custom-window tracking, Multi-SIM, Smart High Usage Detection, usage insights), and direct links to `omsn1528/df_v3` GitHub & Releases.
- **Post-Update Notification & Manual GitHub Fallback:** Added `PeakExe has been updated to V{version}` notification on upgrade (`MainActivity.kt`) and a **Download on GitHub ↗** button on the Update modal (`index.html`).

### Fixed
- **YouTube Download & Logging (`media.py`):** Added `/b` format fallbacks (without `+ba` on Android), streamlined YouTube client routes (`direct` → `web_embedded,default` → `android_sdkless` → `ios`), and wired `_YdlLogger` so all `yt-dlp` warnings & errors are scrubbed and logged.
- **MIUI / HyperOS APK Installer Fallback (`MainActivity.kt`):** Automatically falls back to the standard Android package installer when `PackageInstaller` returns `INSTALL_FAILED_VERIFICATION_FAILURE`.
- **Single Update-Check Toast (`index.html`):** Removed the duplicate "You're on the latest version" toast when tapping **Check for updates**.
- **Timestamped Log Exports (`server.py`):** Standardized exported log filenames to `PeakCut_Diagnostics_ddmmyyyy_HHMMSS.zip`, `PeakCut_Errors_ddmmyyyy_HHMMSS.txt`, and `PeakCut_CustomLogs_ddmmyyyy_HHMMSS.txt`.

---

## [1.2.7] - 2026-12-27

### Fixed
- **FFmpegKit `Protocol not found` (`PX-236951-3CBC`):** Added `_local_http_proxy()` in `media.py` (`127.0.0.1` HTTP→HTTPS Range proxy using `httpx`) so `download_section()` and `download_audio_range()` stream over plain HTTP into `FFmpegKit` (which is built without TLS) while Python handles TLS, redirects, YouTube headers, and `Range:` seeks.
- **Timestamped Diagnostics Exports:** Updated `server.py` to export diagnostics, error logs, and custom logs as `PeakCut_Diagnostics_ddmmyyyy_HHMMSS.zip`, `PeakCut_Errors_ddmmyyyy_HHMMSS.txt`, and `PeakCut_CustomLogs_ddmmyyyy_HHMMSS.txt`.

---

## [1.2.6] - 2026-12-26

### Fixed
- **FFmpegKit Error Reporting (`PX-146074-6E02`):** Added `scrubOutput()` and `summarizeError()` (with `allLogsAsString` / `failStackTrace` fallback) in `FFmpegBridge.kt` and boundary-safe `_scrub_urls()` in `media.py` so raw `googlevideo` query strings never hide the real FFmpeg/HTTP/MediaCodec error.
- **MediaTek `h264_mediacodec` → `libx264` Fallback:** Added `disable_mediacodec()` across `android_bridge.py`, `media.py`, and `render.py` so if hardware encoding fails, partial files are deleted and `libx264` takes over cleanly for the rest of the session.

---

## [1.2.5] - 2026-12-26

### Added
- **Smart Auto Style Director wired end-to-end:** `autostyle.plan_clip()` now drives per-clip style switching, all 28 bundled SFX (including 8 Hits), background music pairing (`_add_music()` respects planned tracks), and single-pass SFX mixing (`_add_sfx()`).
- **24h APK Update Cache & `Downloads/PeakExe/` Backup:** Downloaded update APKs are kept for 24 hours, saved to `Downloads/PeakExe/`, reused on **Install APK** (no re-download), and shown with exact filename & path on update cards.
- **Render Speed & Hardware UI:** Upgraded **Settings → Auto Style → Render Speed & Hardware** with hardware pills (`CPU`, `RAM`, `64-bit`, `MediaCodec HW`) and 4 tappable speed cards (`Smart Auto`, `Fast`, `Balanced`, `High Quality`), with all Auto Style toggles ON by default.

### Fixed
- **Caption Accuracy & Sync:** Upgraded Gemini STT audio to `48k` Opus, set `temperature: 0.0` with strict dictionary-English rules (`week` vs `veek`), enabled phonetic match in `brain._same_word()`, and wired `_best_lag()` ±1.2s energy alignment + `0.05s` `CAPTION_LEAD`.
- **Scroll-Stopping Hook Headings & Smooth Effects:** Unified `brain.py` hook rules (curiosity/question + optional contextual emoji), added smoothstep/decay easing for zoom/shake/flash in `clipstudio.py`, softened `sidechaincompress` ducking (`420ms`), and added subtle active-word pop in `render.py`.
- **Clearer APK Naming & Labels:** Renamed release APKs to `PeakExe-v{version}-64bit-arm64-v8a.apk` and `PeakExe-v{version}-32bit-armeabi-v7a.apk`, and added **Recommended** badges on **Auto Style** & **Gemini**.

---

## [1.2.4] - 2026-12-26

### Fixed
- **Faster clipping & download resilience:** Tightened Android `yt-dlp` retry caps, skipped redundant `section_direct` / `libx264` retries, used `h264_mediacodec` for clip trims with `libx264` fallback, and added 2s fail-fast on offline/DNS (`Errno 7`) and DRM errors.
- **Gemini 400/429/503 & STT JSON recovery:** Preserved full API errors, stripped invalid `response_schema` on `400`, rotated models on `429`/`503`, and added safe JSON recovery in `transcribe.py`.
- **Smart Hardware Render Speed:** Auto-detects CPU, RAM, 64-bit ABI, and `MediaCodec` to pick `Fast`, `Balanced`, or `High Quality` blur & encode presets (configurable in **Settings → Auto Style**).
- **AI Model Dropdown & Diagnostics:** Replaced hidden `<datalist>` with a visible model dropdown + `+ Fallback` button, and fixed `pxlog.py` so bug reports never mask real errors with `APP_ERROR`.

---

## [1.2.3] - 2026-12-26

### Fixed
- **Screen-off & background clipping (`PX-905547-8423`):** Broadened audio format fallbacks, added transient network/socket drop retries, added video-to-audio fallback, and switched to `WIFI_MODE_FULL_HIGH_PERF` with refreshed wake locks so clipping keeps running when locked or switching apps.
- **APK signing & compatibility:** Enabled v1, v2, and v3 APK signing for broader Android 8.0–15+ installer compatibility.

### Changed
- **Versioned APK filename:** Release APKs are now named `PeakExe-v{version}-b{build}.apk` instead of generic `PeakExe-release-signed.apk`, with Android requirements documented in README and release notes.

---

## [1.2.2] - 2026-12-26

### Fixed
- **Subtitle sync & sticking:** Capped word durations (`MAX_WORD_DUR`), expired active highlights at `w_end + 0.12s`, tightened `CAPTION_LEAD`, eliminated duplicate STT passes, and added a `facecam.py` degenerate corner-box guard.
- **Gemini 404 & YouTube quality:** Added automatic `gemini-3.5-flash-lite` fallback for deprecated `gemini-2.5-flash` and enforced `480p`/`720p`/`1080p` quality caps.
- **In-app APK updater & changelog:** Switched to `PackageInstaller.Session` for reliable in-place updates on Android 12/MIUI, sped up downloads with a 256 KB buffer, and fixed per-version changelog generation.

### Added
- **Intelligent Auto Style & Settings:** Smart AI/heuristic planner for music, effects, and SFX (only where they fit) with a dedicated **Auto Style** Settings screen.
- **Refreshed UI & Navigation:** Light warm Settings vertical list → full-page detail navigation, upgraded Sidebar drawer, instant mobile layout, and `OPEN`/`EXIT` notification buttons.

## [1.2.1] - 2026-12-25

### Fixed
- **YouTube `"This video is DRM protected"` & 403 route failures (`PX-030633-2FE7`, `PX-972921-3DC5`, `PX-902116-46FD`):**
  - Updated `studio/media.py` so `DRM protected` responses on one YouTube client route (`android_sdkless`, etc.) fall through to the remaining routes (`android_vr`, `ios`, `tv_embedded`, `web_safari`, `mweb`, `direct`, `tv_nocookie`) instead of aborting immediately.
  - Reordered Android YouTube routes and removed `http_chunk_size` range chunking to reduce HTTP 403 refusals on `android_vr`.
- **Direct Telegram app redirect (`openTelegram`):**
  - Added `PeakExeAndroid.openTelegram()` in `MainActivity.kt` (and `https://t.me/...` interception in `openExternalUrl()`) to launch the Telegram app directly via `tg://resolve?domain=om_n_15` instead of opening a browser URL that may fail to load.
- **Clip Studio lag & resume fixes:**
  - Memoized `stuGroups()` word grouping, skipped redundant DOM/overlay/filter work in `stuWire()` when paused and unchanged, avoided re-applying identical CSS `filter`/background strings, and resumed `stuWire()` on `visibilitychange`.
- **Additional log fixes from device diagnostics:**
  - Added a `threading.Lock()` around `templates.sample()` in `studio/templates.py` to prevent concurrent `style-sample.tmp.mp4` `FileNotFoundError` (`PX-550108-3978`).
  - Increased `facecam.py` AI vision timeout from 25s to 45s (`PX-360963-6705`) and added automatic `gemini-2.5-flash` fallback in `studio/ai.py` when a deprecated Gemini model returns HTTP 404 (`PX-772066-B326`).

### Changed
- **Default Style set to Auto (`auto`):**
  - Updated `studio/templates.py` (`default_id`, `pick`, `set_default`) and `index.html` so **Auto Style** is the fixed default for new jobs (while still allowing users to pick any other style).
- **Public-ready cleanup:**
  - Removed internal comment wording and verified zero personal keys, local paths, or sensitive data in the repository.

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
