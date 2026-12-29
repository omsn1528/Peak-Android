/* PeakExe v1.4.4 — Launch Site Interactions & Release Hydration */
(function () {
  "use strict";

  const THEME_KEY = "peakexe-theme";
  const FALLBACK_RELEASE_URL = "https://github.com/omsn1528/PeakExe-Android/releases/latest";
  const FALLBACK_VERSION = "1.4.4";

  const root = document.documentElement;

  /* ── Toast helper ───────────────────────────────────────────── */
  const toastEl = document.getElementById("toast");
  let toastTimer = null;

  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toastEl.classList.remove("is-visible");
    }, 2200);
  }

  /* ── Theme switcher ─────────────────────────────────────────── */
  const themeBtn = document.getElementById("theme-toggle");

  function applyTheme(theme) {
    const next = theme === "light" ? "light" : "dark";
    root.dataset.theme = next;
    try {
      window.localStorage.setItem(THEME_KEY, next);
    } catch (_) {
      // Ignore storage errors in private browsing
    }
    if (themeBtn) {
      themeBtn.setAttribute(
        "aria-label",
        next === "light" ? "Switch to dark theme" : "Switch to light theme"
      );
      themeBtn.setAttribute("title", next === "light" ? "Dark theme" : "Light theme");
    }
  }

  if (themeBtn) {
    applyTheme(root.dataset.theme || "dark");
    themeBtn.addEventListener("click", () => {
      applyTheme(root.dataset.theme === "light" ? "dark" : "light");
    });
  }

  /* ── Mobile navigation drawer ───────────────────────────────── */
  const menuBtn = document.getElementById("menu-toggle");
  const mobileDrawer = document.getElementById("mobile-drawer");

  if (menuBtn && mobileDrawer) {
    menuBtn.addEventListener("click", () => {
      const open = mobileDrawer.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", String(open));
    });

    mobileDrawer.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        mobileDrawer.classList.remove("is-open");
        menuBtn.setAttribute("aria-expanded", "false");
      });
    });
  }

  /* ── Interactive Studio Showcase tabs ───────────────────────── */
  const STUDIO_TABS = {
    home: {
      img: "screenshots/home-clips.jpg",
      alt: "PeakExe Home screen and generated vertical clips",
      title: "All Videos & Generated Clips",
      desc: "Paste a YouTube, Twitch, or Kick link—or share straight from any app. Score viral moments, preview synced 9:16 clips, and export or post in one tap.",
      bullets: [
        "Supports Android ACTION_SEND for shared links and local videos",
        "Zero-copy local video reuse keeps originals safe in your gallery",
        "One-tap preview, Clip Studio edit, gallery save, or social post",
      ],
    },
    create: {
      img: "screenshots/create-clips.jpg",
      alt: "PeakExe Make Clips screen and style picker",
      title: "Make Clips & Auto Style Picker",
      desc: "Tune clip count, duration, viral score threshold, and clipping mode (Tell AI, Quick Trim, Clip It Yourself, or Rising now). Let Auto Style direct the rest.",
      bullets: [
        "20+ caption & vertical layout presets ready out of the box",
        "Up to 50 clips per video with 480p / 720p / 1080p data saver",
        "Smart Auto picks styles, music, SFX, and effects per clip",
      ],
    },
    apps: {
      img: "screenshots/connected-apps.jpg",
      alt: "PeakExe mobile-first Connected Apps screen with Zernio and direct OAuth",
      title: "Connected Apps & Publishing (New in v1.4.4)",
      desc: "Redesigned mobile-first cards for Zernio All-in-One and direct OAuth across YouTube, Instagram, TikTok, X, LinkedIn, and Threads.",
      bullets: [
        "One Zernio API key connects 6 social platforms simultaneously",
        "Instagram Paste code URL flow fixes Meta Unsafe login blocked",
        "Real browser handoff with full-width tappable setup controls",
      ],
    },
    settings: {
      img: "screenshots/settings.jpg",
      alt: "PeakExe Settings dashboard",
      title: "AI Keys, Render Speed & Diagnostics",
      desc: "Control everything locally from one clean dashboard—BYO AI keys, Groq Whisper caption key, hardware render presets, OTA Quick Patches, and logs.",
      bullets: [
        "Separate Primary + Fallback AI model dropdowns",
        "Hardware pills (CPU, RAM, 64-bit, MediaCodec HW) + 4 speed presets",
        "Timestamped diagnostics ZIP export for instant Telegram support",
      ],
    },
  };

  const tabButtons = Array.from(document.querySelectorAll("[data-studio-tab]"));
  const studioImg = document.getElementById("studio-img");
  const studioTitle = document.getElementById("studio-title");
  const studioDesc = document.getElementById("studio-desc");
  const studioBullets = document.getElementById("studio-bullets");

  function setStudioTab(key) {
    const data = STUDIO_TABS[key];
    if (!data) return;

    tabButtons.forEach((btn) => {
      const active = btn.dataset.studioTab === key;
      btn.setAttribute("aria-selected", String(active));
      btn.tabIndex = active ? 0 : -1;
    });

    if (studioImg) {
      studioImg.src = data.img;
      studioImg.alt = data.alt;
    }
    if (studioTitle) studioTitle.textContent = data.title;
    if (studioDesc) studioDesc.textContent = data.desc;
    if (studioBullets) {
      studioBullets.innerHTML = "";
      data.bullets.forEach((text) => {
        const li = document.createElement("li");
        li.innerHTML =
          '<span class="check-icon" aria-hidden="true">' +
          '<svg width="12" height="12" viewBox="0 0 16 16" fill="none">' +
          '<path d="M3 8.5L6.2 11.7L13 4.8" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>' +
          "</svg></span>";
        const span = document.createElement("span");
        span.textContent = text;
        li.appendChild(span);
        studioBullets.appendChild(li);
      });
    }
  }

  tabButtons.forEach((btn, idx) => {
    btn.addEventListener("click", () => setStudioTab(btn.dataset.studioTab));
    btn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const dir = e.key === "ArrowRight" ? 1 : -1;
      const next = (idx + dir + tabButtons.length) % tabButtons.length;
      tabButtons[next].focus();
      setStudioTab(tabButtons[next].dataset.studioTab);
    });
  });

  /* ── Caption Demo Videos (play/pause cleanly, one active) ──── */
  const demoCards = Array.from(document.querySelectorAll("[data-demo-card]"));

  function updateDemoBtn(video, btn) {
    if (!btn) return;
    btn.textContent = video.paused ? "▶ Play" : "❚❚ Pause";
    btn.setAttribute("aria-pressed", String(!video.paused));
  }

  demoCards.forEach((card) => {
    const video = card.querySelector("video");
    const btn = card.querySelector("[data-demo-toggle]");
    if (!video || !btn) return;

    const toggle = () => {
      if (video.paused) {
        demoCards.forEach((other) => {
          const ov = other.querySelector("video");
          const ob = other.querySelector("[data-demo-toggle]");
          if (ov && ov !== video && !ov.paused) {
            ov.pause();
            updateDemoBtn(ov, ob);
          }
        });
        video.play().then(
          () => updateDemoBtn(video, btn),
          () => showToast("Tap again to play preview")
        );
      } else {
        video.pause();
        updateDemoBtn(video, btn);
      }
    };

    btn.addEventListener("click", toggle);
    video.addEventListener("click", toggle);
    video.addEventListener("play", () => updateDemoBtn(video, btn));
    video.addEventListener("pause", () => updateDemoBtn(video, btn));
  });

  /* ── Copy helper for SHA-256 checksums ──────────────────────── */
  function copyText(text, label) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => showToast(label + " copied"),
        () => fallbackCopy(text, label)
      );
    } else {
      fallbackCopy(text, label);
    }
  }

  function fallbackCopy(text, label) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast(label + " copied");
    } catch (_) {
      showToast("Could not copy " + label);
    }
    document.body.removeChild(ta);
  }

  /* ── Release Metadata Hydration (./release.json) ────────────── */
  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }

  function renderChecksums(rel) {
    const box = document.getElementById("checksum-box");
    if (!box) return;
    const rows = [];
    if (rel.arm64Sha256) {
      rows.push({ label: "arm64 SHA-256", value: String(rel.arm64Sha256) });
    }
    if (rel.arm32Sha256) {
      rows.push({ label: "arm32 SHA-256", value: String(rel.arm32Sha256) });
    }
    if (!rows.length) {
      box.hidden = true;
      return;
    }

    box.innerHTML = "";
    rows.forEach((row) => {
      const wrap = document.createElement("div");
      wrap.className = "checksum-row";

      const val = document.createElement("span");
      val.className = "checksum-val";
      val.title = row.value;
      val.textContent = row.label + ": " + row.value;

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "copy-btn";
      btn.textContent = "Copy";
      btn.addEventListener("click", () => copyText(row.value, row.label));

      wrap.appendChild(val);
      wrap.appendChild(btn);
      box.appendChild(wrap);
    });
    box.hidden = false;
  }

  function renderNotes(notes) {
    const list = document.getElementById("release-notes-list");
    if (!list || !notes) return;
    const items = Array.isArray(notes)
      ? notes
      : String(notes)
          .split(/\r?\n/)
          .map((line) => line.replace(/^[-*]\s*/, "").trim())
          .filter(Boolean);
    if (!items.length) return;

    list.innerHTML = "";
    items.slice(0, 8).forEach((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      list.appendChild(li);
    });
  }

  function formatBytes(val) {
    if (typeof val === "string" && /[a-z]/i.test(val)) return val.trim();
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return "";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function applyRelease(rel) {
    if (!rel || typeof rel !== "object") return;
    const rawVer = String(rel.version || "").trim().replace(/^v/i, "");
    const version = /^\d+\.\d+/.test(rawVer) ? rawVer : FALLBACK_VERSION;

    document.querySelectorAll("[data-release-version]").forEach((el) => {
      el.textContent = "v" + version;
    });

    const arm64Btn = document.getElementById("dl-arm64");
    const arm32Btn = document.getElementById("dl-arm32");
    const headerDl = document.getElementById("header-dl");

    if (arm64Btn) {
      arm64Btn.href = rel.arm64Url || FALLBACK_RELEASE_URL;
      const sizeTxt = formatBytes(rel.arm64Size);
      arm64Btn.textContent = "Download arm64 APK" + (sizeTxt ? " (" + sizeTxt + ")" : "");
    }

    if (arm32Btn) {
      arm32Btn.href = rel.arm32Url || FALLBACK_RELEASE_URL;
      const sizeTxt = formatBytes(rel.arm32Size);
      arm32Btn.textContent = "32-bit arm32" + (sizeTxt ? " (" + sizeTxt + ")" : "");
    }

    if (headerDl) {
      headerDl.href = rel.arm64Url || FALLBACK_RELEASE_URL;
    }

    const publishedEl = document.getElementById("release-date");
    if (publishedEl && rel.publishedAt) {
      publishedEl.textContent = "Published " + formatDate(rel.publishedAt);
    }

    const metaDateEl = document.getElementById("hero-release-date");
    if (metaDateEl && rel.publishedAt) {
      metaDateEl.textContent = "Updated " + formatDate(rel.publishedAt);
    }

    renderChecksums(rel);
    renderNotes(rel.notes);
  }

  if (window.fetch) {
    window
      .fetch("./release.json", { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data) applyRelease(data);
      })
      .catch(() => {
        // Graceful fallback to static v1.4.4 metadata & GitHub Releases link
      });
  }
})();
