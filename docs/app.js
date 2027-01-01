/* PeakExe v1.4.5 · PeakExe Port For Peakcut — Launch Site Interactions */
(function () {
  "use strict";

  const THEME_KEY = "peakexe-theme";
  const THEMES = ["midnight", "amoled", "daylight"];
  const THEME_META = {
    midnight: { label: "Midnight", color: "#07080c" },
    amoled: { label: "AMOLED", color: "#000000" },
    daylight: { label: "Daylight", color: "#f7f8fb" },
  };
  const FALLBACK_RELEASE_URL = "https://github.com/omsn1528/PeakExe-Android/releases/latest";
  const FALLBACK_VERSION = "1.4.5";

  const root = document.documentElement;
  const prefersReducedMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ── Toast helper ─────────────────────────────────────────────── */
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

  /* ── 3-Way Theme Switcher (Midnight / AMOLED / Daylight) ──────── */
  const themeBtn = document.getElementById("theme-toggle");
  const themeLabel = document.getElementById("theme-label");
  const themeMetaTag = document.querySelector('meta[name="theme-color"]');

  function normalizeTheme(val) {
    if (THEMES.includes(val)) return val;
    if (val === "light") return "daylight";
    return "midnight";
  }

  function applyTheme(theme, persist) {
    const next = normalizeTheme(theme);
    root.dataset.theme = next;
    const info = THEME_META[next];
    if (themeLabel) themeLabel.textContent = info.label;
    if (themeMetaTag) themeMetaTag.setAttribute("content", info.color);
    if (themeBtn) {
      themeBtn.setAttribute(
        "aria-label",
        "Theme: " + info.label + ". Tap to switch theme."
      );
      themeBtn.setAttribute("title", "Theme: " + info.label + " (tap to cycle)");
    }
    if (persist) {
      try {
        window.localStorage.setItem(THEME_KEY, next);
      } catch (_) {
        // Ignore storage errors in private browsing
      }
    }
  }

  applyTheme(root.dataset.theme || "midnight", false);

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const current = normalizeTheme(root.dataset.theme);
      const next = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
      applyTheme(next, true);
      showToast(THEME_META[next].label + " theme");
    });
  }

  /* ── Mobile Navigation Drawer ─────────────────────────────────── */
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

  /* ── Auto-Animated 4-Screenshot Hero Phone Showcase ───────────── */
  const HERO_SLIDES = [
    {
      kicker: "01 / 04",
      title: "Home & Viral Clips",
      desc: "Browse generated reels, check quick status, and launch new jobs cleanly.",
    },
    {
      kicker: "02 / 04",
      title: "Composer 2.0",
      desc: "Auto Style, 1.1x speed pass, Hinglish captions & 28 CC0 SFX.",
    },
    {
      kicker: "03 / 04",
      title: "Connected Apps",
      desc: "Mobile-first cards for 7 social apps with Instagram Paste code URL.",
    },
    {
      kicker: "04 / 04",
      title: "Settings & Memory",
      desc: "BYO AI keys, Groq Whisper, scroll restore & safe OTA updates.",
    },
  ];

  const heroStage = document.getElementById("hero-stage");
  const heroPhone = document.getElementById("hero-phone");
  const slideEls = Array.from(document.querySelectorAll("#hero-screen .screen-slide"));
  const pillEls = Array.from(document.querySelectorAll("[data-stage-tab]"));
  const stageKicker = document.getElementById("stage-kicker");
  const stageTitle = document.getElementById("stage-title");
  const stageDesc = document.getElementById("stage-desc");
  const autoplayBtn = document.getElementById("stage-autoplay-btn");

  const SLIDE_INTERVAL_MS = 3800;
  let activeSlide = 0;
  let isPaused = Boolean(prefersReducedMotion);
  let slideTimer = null;

  function restartPillAnimation(pill) {
    const fill = pill.querySelector(".stage-pill-fill");
    if (!fill) return;
    fill.style.animation = "none";
    void fill.offsetWidth;
    fill.style.animation = "";
  }

  function renderSlide(index, resetTimer) {
    const total = HERO_SLIDES.length;
    activeSlide = ((index % total) + total) % total;
    const meta = HERO_SLIDES[activeSlide];

    slideEls.forEach((img, i) => {
      if (i === activeSlide && img.loading === "lazy") {
        img.loading = "eager";
      }
      img.classList.toggle("is-active", i === activeSlide);
    });
    // Warm up next slide so crossfade never flashes blank
    const nextSlide = slideEls[(activeSlide + 1) % total];
    if (nextSlide && nextSlide.loading === "lazy") {
      nextSlide.loading = "eager";
    }

    pillEls.forEach((pill, i) => {
      const active = i === activeSlide;
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-selected", String(active));
      pill.tabIndex = active ? 0 : -1;
      if (active) restartPillAnimation(pill);
    });

    if (stageKicker) stageKicker.textContent = meta.kicker;
    if (stageTitle) stageTitle.textContent = meta.title;
    if (stageDesc) stageDesc.textContent = meta.desc;

    if (resetTimer && !isPaused) startSlideTimer();
  }

  function stopSlideTimer() {
    window.clearInterval(slideTimer);
    slideTimer = null;
  }

  function startSlideTimer() {
    stopSlideTimer();
    if (isPaused || slideEls.length < 2) return;
    slideTimer = window.setInterval(() => {
      renderSlide(activeSlide + 1, false);
    }, SLIDE_INTERVAL_MS);
  }

  function setPaused(paused) {
    isPaused = paused;
    if (heroStage) heroStage.classList.toggle("is-paused", paused);
    if (autoplayBtn) {
      autoplayBtn.classList.toggle("is-paused", paused);
      autoplayBtn.setAttribute(
        "aria-label",
        paused ? "Resume screenshot slideshow" : "Pause screenshot slideshow"
      );
    }
    if (paused) {
      stopSlideTimer();
    } else {
      const activePill = pillEls[activeSlide];
      if (activePill) restartPillAnimation(activePill);
      startSlideTimer();
    }
  }

  if (heroStage && slideEls.length) {
    pillEls.forEach((pill) => {
      pill.addEventListener("click", () => {
        const idx = Number(pill.dataset.stageTab || 0);
        setPaused(true);
        renderSlide(idx, false);
      });
    });

    if (autoplayBtn) {
      autoplayBtn.addEventListener("click", () => {
        setPaused(!isPaused);
      });
    }

    if (heroPhone) {
      // Touch swipe support on the phone mockup
      let touchStartX = 0;
      let touchStartY = 0;

      heroPhone.addEventListener(
        "touchstart",
        (e) => {
          if (!e.touches || !e.touches.length) return;
          touchStartX = e.touches[0].clientX;
          touchStartY = e.touches[0].clientY;
        },
        { passive: true }
      );

      heroPhone.addEventListener(
        "touchend",
        (e) => {
          if (!e.changedTouches || !e.changedTouches.length) return;
          const dx = e.changedTouches[0].clientX - touchStartX;
          const dy = e.changedTouches[0].clientY - touchStartY;
          if (Math.abs(dx) > 36 && Math.abs(dx) > Math.abs(dy) * 1.2) {
            setPaused(true);
            renderSlide(activeSlide + (dx < 0 ? 1 : -1), false);
          }
        },
        { passive: true }
      );

      heroPhone.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight") {
          e.preventDefault();
          setPaused(true);
          renderSlide(activeSlide + 1, false);
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          setPaused(true);
          renderSlide(activeSlide - 1, false);
        }
      });
    }

    // Pause automatically while tab is hidden
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        stopSlideTimer();
      } else if (!isPaused) {
        startSlideTimer();
      }
    });

    setPaused(isPaused);
    renderSlide(0, !isPaused);
  }

  /* ── Mobile Horizontal Snap-Scroll Dot Indicators ─────────────── */
  document.querySelectorAll("[data-carousel]").forEach((track) => {
    const key = track.dataset.carousel;
    const dotsWrap = document.querySelector('[data-dots-for="' + key + '"]');
    if (!dotsWrap) return;

    const items = Array.from(track.querySelectorAll(".snap-item"));
    if (items.length < 2) return;

    dotsWrap.innerHTML = "";
    const dots = items.map((_, i) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "carousel-dot" + (i === 0 ? " is-active" : "");
      btn.setAttribute("aria-label", "Go to card " + (i + 1) + " of " + items.length);
      btn.addEventListener("click", () => {
        items[i].scrollIntoView({ behavior: "smooth", inline: "start", block: "nearest" });
      });
      dotsWrap.appendChild(btn);
      return btn;
    });

    let rafId = null;
    function syncActiveDot() {
      const trackLeft = track.getBoundingClientRect().left;
      let bestIdx = 0;
      let bestDist = Infinity;
      items.forEach((item, i) => {
        const dist = Math.abs(item.getBoundingClientRect().left - trackLeft);
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = i;
        }
      });
      dots.forEach((d, i) => d.classList.toggle("is-active", i === bestIdx));
    }

    track.addEventListener(
      "scroll",
      () => {
        if (rafId) return;
        rafId = window.requestAnimationFrame(() => {
          syncActiveDot();
          rafId = null;
        });
      },
      { passive: true }
    );
  });

  /* ── Caption Demo Videos (One Active at a Time) ───────────────── */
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

  /* ── Copy Helper for SHA-256 Checksums ────────────────────────── */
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

  /* ── Release Metadata Hydration (./release.json) ──────────────── */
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

  function cleanPlainLine(line) {
    return String(line || "")
      .replace(/^[-*•]\s*/, "")
      .replace(/\*\*(.+?)\*\*/g, "$1")
      .replace(/__(.+?)__/g, "$1")
      .replace(/`([^`]+)`/g, "$1")
      .trim();
  }

  function formatBytes(val) {
    if (typeof val === "string" && /[a-z]/i.test(val)) return val.trim();
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return "";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function renderChecksums(rel) {
    const box = document.getElementById("checksum-box");
    if (!box) return;
    const rows = [];
    if (rel.arm64Sha256) rows.push({ label: "arm64 SHA-256", value: String(rel.arm64Sha256) });
    if (rel.arm32Sha256) rows.push({ label: "arm32 SHA-256", value: String(rel.arm32Sha256) });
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
    const card = document.getElementById("live-release-card");
    const list = document.getElementById("release-notes-list");
    if (!card || !list || !notes) return;

    const items = Array.isArray(notes)
      ? notes.map(cleanPlainLine).filter(Boolean)
      : String(notes)
          .split(/\r?\n/)
          .map(cleanPlainLine)
          .filter((line) => line && !/^#{1,6}\s/.test(line));

    if (!items.length) return;

    list.innerHTML = "";
    items.slice(0, 10).forEach((text) => {
      const li = document.createElement("li");
      li.textContent = text;
      list.appendChild(li);
    });
    card.hidden = false;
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
      const span = arm64Btn.querySelector("span");
      const label = "Download APK" + (sizeTxt ? " (" + sizeTxt + ")" : "");
      if (span) span.textContent = label;
      else arm64Btn.textContent = label;
    }

    if (arm32Btn) {
      arm32Btn.href = rel.arm32Url || FALLBACK_RELEASE_URL;
      const sizeTxt = formatBytes(rel.arm32Size);
      arm32Btn.textContent = "arm32" + (sizeTxt ? " (" + sizeTxt + ")" : " APK");
    }

    if (headerDl) {
      headerDl.href = rel.arm64Url || FALLBACK_RELEASE_URL;
    }

    const publishedEl = document.getElementById("release-date");
    if (publishedEl && rel.publishedAt) {
      publishedEl.textContent = formatDate(rel.publishedAt);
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
        // Keep static v1.4.5 fallback content cleanly
      });
  }
})();
