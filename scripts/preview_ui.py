"""Zero-install localhost UI preview server for PeakExe (uses Python stdlib only, 0 internet data)."""
import http.server
import json
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "app" / "src" / "main" / "assets" / "web"
PORT = int(os.environ.get("PEAKEXE_PREVIEW_PORT", "8766"))

_AUTOSTYLE = {
    "add_music": True,
    "add_sfx": True,
    "add_effects": True,
    "change_styles": True,
    "switch_style": True,
    "intensity": "medium",
    "use_ai": True,
    "music_volume": 0.16,
    "sfx_volume": 0.45,
    "render_speed": "auto",
    "hardware": {
        "detected": "balanced",
        "cores": os.cpu_count() or 8,
        "ram_gb": 5.6,
        "is_64bit": sys.maxsize > 2**32,
        "mediacodec": True,
    },
}

_AI = {
    "provider": "gemini",
    "label": "Gemini",
    "ready": True,
    "has_key": True,
    "key_hint": "••••",
    "base_url": "",
    "models": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
    "providers": [
        {"id": "gemini", "label": "Gemini", "needs_key": True, "key_url": "https://aistudio.google.com/apikey", "example": "gemini-3.5-flash-lite", "address": ""},
        {"id": "openai", "label": "OpenAI", "needs_key": True, "key_url": "https://platform.openai.com/api-keys", "example": "gpt-4o-mini", "address": ""},
        {"id": "groq", "label": "Groq", "needs_key": True, "key_url": "https://console.groq.com/keys", "example": "llama-3.3-70b-versatile", "address": ""},
        {"id": "openrouter", "label": "OpenRouter", "needs_key": True, "key_url": "https://openrouter.ai/keys", "example": "google/gemini-3.5-flash-lite", "address": ""},
        {"id": "custom", "label": "Custom (OpenAI-compatible)", "needs_key": False, "key_url": "", "example": "", "address": ""},
    ],
}

_UPDATE = {
    "has_update": True,
    "current": "1.2.4",
    "current_code": 117,
    "latest": "1.2.5",
    "versionCode": 118,
    "buildDate": "26 Dec 2026",
    "installed_build_date": "26 Dec 2026",
    "tag": "latest",
    "track": "signed",
    "apk_name": "PeakExe-v1.2.5-64bit-arm64-v8a.apk",
    "apk_size": 87055829,
    "apk_url": "https://github.com/omsn1528/PeakExe-Android/releases/download/latest/PeakExe-v1.2.5-64bit-arm64-v8a.apk",
    "notes": [
        "Smart Auto Style Director wired end-to-end",
        "Improved caption accuracy & sync",
        "24h APK update cache in Downloads/PeakExe/",
    ],
}


class PreviewHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, data, code=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            return self._send_json({"ok": True, "preview": True})
        if path == "/api/status":
            return self._send_json({
                "ok": True,
                "user": {"name": "Preview User", "email": "local@preview"},
                "ai": _AI,
                "update": _UPDATE,
                "keep_days": 0,
                "accounts": [],
            })
        if path == "/api/autostyle":
            return self._send_json(_AUTOSTYLE)
        if path == "/api/ai":
            return self._send_json(_AI)
        if path == "/api/storage":
            return self._send_json({
                "path": "/storage/emulated/0/Download/PeakExe",
                "drive": "Internal Storage",
                "used_gb": 1.2,
                "free_gb": 24.0,
                "total_gb": 64.0,
                "min_free_gb": 1.0,
                "full": False,
                "local": True,
                "fixed": True,
                "keep_hours": 0,
            })
        if path in ("/api/updates", "/api/updates/check"):
            return self._send_json(_UPDATE)
        if path.startswith("/api/"):
            return self._send_json({"ok": True, "items": [], "jobs": [], "creators": [], "tracks": [], "templates": []})

        rel = path.lstrip("/")
        if rel in ("", "app") or rel.startswith(("app/", "settings", "styles", "schedule", "studio")):
            target = WEB_DIR / "index.html"
        else:
            target = WEB_DIR / rel
            if not target.is_file():
                target = WEB_DIR / "index.html"

        data = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        self.send_response(200)
        self.send_header("Content-Type", ctype or "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        path = urlparse(self.path).path
        body = self._read_json()
        if path == "/api/autostyle":
            _AUTOSTYLE.update({k: v for k, v in body.items() if k != "hardware"})
            return self._send_json(_AUTOSTYLE)
        return self._send_json({"ok": True})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/ai/models":
            return self._send_json({"models": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"]})
        if path == "/api/ai/test":
            return self._send_json({"ok": True, "model": _AI["models"][0], "tokens": 12, "answer": "ok"})
        return self._send_json({"ok": True})


if __name__ == "__main__":
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), PreviewHandler)
    print(f"PeakExe UI Preview running at http://127.0.0.1:{PORT}/app (Ctrl+C to stop)")
    srv.serve_forever()
