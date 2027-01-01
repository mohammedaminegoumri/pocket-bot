"""PlayGama bot — Pocket Station (GitHub Actions ready).

Modes:
  full         → solve levels 1→50
  reach_level  → solve up to TARGET_LEVEL
  hint_ad      → play PLAY_TIME seconds, click Hint → watch ad → close

Environment variables (all optional):
  PROXIES           one proxy per line (same formats as GUI)
  BOT_MODE          full | reach_level | hint_ad        (default: full)
  PLAY_TIME         seconds per run, 0 = unlimited      (default: 780)
  TARGET_LEVEL      level N for reach_level             (default: 10)
  HINT_AD_SECONDS   free-play seconds before HINT       (default: 780)
  TOTAL_RUNS        how many runs to perform            (default: 1)
  PARALLEL          parallel workers                    (default: 1)
  HEADLESS          "1"/"true" (default) or "0"/"false"
  MOVES_FILE        path to moves JSON                  (default: ./Pocket-Station-Moves.json)
  PROXY_TYPE        http | https | socks4 | socks5      (default: http)
  HINT_EVERY        periodic HINT every N levels        (default: 10)
  NAV_TIMEOUT_MS    page.goto timeout                   (default: 60000)
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from playwright.sync_api import sync_playwright, Browser, Page, Frame


def _safe(fn, *args, default=None, retries: int = 1, **kwargs):
    """Call fn with retries on any exception."""
    last = None
    for i in range(retries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(0.1 * (i + 1))
    return default

GAME_URL = "https://playgama.com/sandbox/game/hmfxfcfdlxwbt5"
MOVES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "Pocket-Station-Moves.json")
ERROR_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "pocket_errors.log")
TRACE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "pocket_trace.json")

VIEWPORTS = [
    (1366, 768), (1920, 1080), (1536, 864), (1440, 900),
    (1280, 720), (1600, 900), (1280, 800), (1024, 768),
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
]

LOCALES = ["en-US", "en-GB", "fr-FR", "de-DE", "es-ES", "pt-BR", "ar-MA"]
TIMEZONES = ["America/New_York", "Europe/London", "Europe/Paris", "Europe/Berlin",
             "America/Sao_Paulo", "Africa/Casablanca", "Asia/Dubai", "America/Mexico_City"]

STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => {
    const p = [ {name: 'Chrome PDF Plugin'}, {name: 'Chrome PDF Viewer'},
                {name: 'Native Client'} ];
    p.item = i => p[i];
    p.refresh = () => {};
    return p;
}});
window.chrome = window.chrome || { runtime: {} };
const origQuery = window.navigator.permissions && window.navigator.permissions.query;
if (origQuery) {
    window.navigator.permissions.query = (params) => (
        params && params.name === 'notifications'
            ? Promise.resolve({ state: Notification.permission })
            : origQuery(params)
    );
}
"""

VALID_SCHEMES = {"http", "https", "socks4", "socks5"}

DISMISS_TEXTS = [
    "watch an ad for 1 hint", "watch ad", "watch video",
    "consent", "accept all", "accept cookies", "accept", "i agree", "agree",
    "allow all", "got it", "ok",
    "i am 18", "i am over 18", "enter", "continue", "start playing",
    "play now", "let's play",
    "close", "no thanks", "not now", "later", "skip", "dismiss",
    "×", "✕", "x",
]

AD_CLOSE_TEXTS = [
    "close", "skip", "skip ad", "continue", "claim", "collect", "done",
    "got it", "no thanks", "×", "✕", "x", "close ad", "close video",
]

AD_WAIT_TEXTS = [
    "ad will close in", "seconds", "skip in", "reward in",
    "please wait", "loading ad", "ad in",
]

NEVER_CLICK = {
    "buy", "purchase", "subscribe", "download", "install", "share",
    "logout", "sign out", "delete", "leave", "exit game", "back to site",
}

_MOVE_KEYS = ["KeyW", "KeyA", "KeyS", "KeyD",
              "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]


# --------------------------------------------------------------------------- #
# Logging / errors
# --------------------------------------------------------------------------- #

def _log_error(log: Optional[Callable[[str], None]], where: str,
               exc: Optional[BaseException] = None,
               detail: str = ""):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"❌ ERROR [{where}] {ts}"]
    if detail:
        lines.append(f"   detail: {detail}")
    if exc is not None:
        lines.append(f"   type: {type(exc).__name__}")
        lines.append(f"   msg : {str(exc).splitlines()[0] if str(exc) else ''}")
        tb = traceback.format_exc()
        lines.append("   traceback:")
        for ln in tb.splitlines()[-8:]:
            lines.append(f"     {ln}")
    block = "\n".join(lines)
    if log:
        try:
            log(block)
        except Exception:
            print(block)
    else:
        print(block)
    try:
        with open(ERROR_LOG, "a", encoding="utf-8") as fh:
            fh.write(block + "\n" + "-" * 70 + "\n")
    except Exception:
        pass


class LevelTrace:
    def __init__(self, level: int, row: str, worker_id: int = 0):
        self.level = level
        self.row = row
        self.worker_id = worker_id
        self.start = time.time()
        self.events: list[dict] = []
        self.key_waits: list[float] = []
        self.focus_clicks = 0
        self.hint_used = False
        self.ad_closed: Optional[bool] = None
        self.replays = 0
        self.timeouts = 0
        self.stuck_retries = 0
        self.moves_start: Optional[int] = None
        self.moves_end: Optional[int] = None
        self.advanced = 0
        self.cleared = False

    def event(self, msg: str, **extra):
        self.events.append({"t": round(time.time() - self.start, 3),
                            "msg": msg, **extra})

    def add_wait(self, seconds: float):
        self.key_waits.append(seconds)

    def to_dict(self) -> dict:
        dur = time.time() - self.start
        avg_wait = (sum(self.key_waits) / len(self.key_waits)
                    if self.key_waits else 0.0)
        max_wait = max(self.key_waits) if self.key_waits else 0.0
        return {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "worker": self.worker_id, "level": self.level, "row": self.row,
            "row_len": len(self.row), "cleared": self.cleared,
            "duration_s": round(dur, 2),
            "key_wait_avg_s": round(avg_wait, 3),
            "key_wait_max_s": round(max_wait, 3),
            "moves_start": self.moves_start, "moves_end": self.moves_end,
            "counter_advanced": self.advanced,
            "focus_clicks": self.focus_clicks,
            "hint_used": self.hint_used, "ad_closed": self.ad_closed,
            "replays": self.replays, "timeouts": self.timeouts,
            "stuck_retries": self.stuck_retries, "events": self.events,
        }

    def log_summary(self, log: Callable[[str], None]):
        d = self.to_dict()
        log(f"✅ LEVEL {self.level} CLEARED  (row={self.row}, "
            f"{d['row_len']} moves)")
        log(f"   ⏱  total={d['duration_s']}s  "
            f"key_wait_avg={d['key_wait_avg_s']}s  "
            f"max_wait={d['key_wait_max_s']}s")
        log(f"   🖱️  focus_clicks={d['focus_clicks']}  "
            f"hint_used={'yes' if d['hint_used'] else 'no'}  "
            f"ad_closed={d['ad_closed']}")
        log(f"   🔁  replays={d['replays']}  timeouts={d['timeouts']}  "
            f"stuck_retries={d['stuck_retries']}")
        log(f"   📈  moves {d['moves_start']}→{d['moves_end']}  "
            f"(counter advanced {d['counter_advanced']}/{d['row_len']})")
        log("   🧠  events:")
        for ev in d["events"][:40]:
            extra = ""
            for k in ("detail", "from", "to", "wait_s"):
                if k in ev:
                    extra += f" {k}={ev[k]}"
            log(f"      · t={ev['t']:>6.2f}s  {ev['msg']}{extra}")
        if len(d["events"]) > 40:
            log(f"      · … {len(d['events']) - 40} more events")

    def save(self):
        try:
            data = []
            if os.path.isfile(TRACE_FILE):
                try:
                    with open(TRACE_FILE, encoding="utf-8") as fh:
                        data = json.load(fh)
                except Exception:
                    data = []
            data.append(self.to_dict())
            if len(data) > 500:
                data = data[-500:]
            with open(TRACE_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        except Exception:
            pass


@dataclass
class BotConfig:
    url: str = GAME_URL
    total_plays: int = 1
    parallel: int = 1
    headless: bool = True
    proxies: list = field(default_factory=list)
    default_proxy_type: str = "http"
    tolerate_missing_hint: bool = True
    blocker_budget: float = 25.0
    moves_file: str = MOVES_FILE
    hint_every_n_levels: int = 10
    key_retries: int = 2
    max_seconds_per_level: float = 60.0
    max_proxy_failures: int = 2
    nav_timeout_ms: int = 45_000
    canvas_timeout_s: float = 25.0
    blocker_per_pass_s: float = 6.0
    ad_max_wait: float = 45.0
    ad_close_timeout: float = 20.0
    mode: str = "full"
    target_level: int = 50
    hint_ad_play_seconds: int = 15
    final_level: int = 50
    play_time_seconds: int = 0
    restart_on_stuck: bool = True
    max_restarts: int = 10
    trace_success: bool = True


# --------------------------------------------------------------------------- #
# Proxy health pool
# --------------------------------------------------------------------------- #

class ProxyPool:
    def __init__(self, proxies: list[dict], max_failures: int = 2):
        self.proxies = list(proxies)
        self.max_failures = max_failures
        self.failures: dict[str, int] = {}
        self.lock = threading.Lock()

    def _alive(self, p: dict) -> bool:
        return self.failures.get(p["server"], 0) < self.max_failures

    def next(self, start_idx: int) -> Optional[dict]:
        if not self.proxies:
            return None
        with self.lock:
            n = len(self.proxies)
            for k in range(n):
                p = self.proxies[(start_idx + k) % n]
                if self._alive(p):
                    return p
            return None

    def mark_failed(self, proxy: Optional[dict]) -> int:
        if not proxy:
            return 0
        with self.lock:
            srv = proxy["server"]
            self.failures[srv] = self.failures.get(srv, 0) + 1
            return self.failures[srv]

    def mark_ok(self, proxy: Optional[dict]):
        if not proxy:
            return
        with self.lock:
            self.failures.pop(proxy["server"], None)

    def dead_servers(self) -> list[str]:
        with self.lock:
            return [s for s, n in self.failures.items()
                    if n >= self.max_failures]

    def alive_count(self) -> int:
        with self.lock:
            return sum(1 for p in self.proxies if self._alive(p))


# --------------------------------------------------------------------------- #
# Proxy parsing
# --------------------------------------------------------------------------- #

def _normalize_scheme(scheme: str) -> str:
    s = (scheme or "").lower()
    if s == "sock5":
        s = "socks5"
    if s not in VALID_SCHEMES:
        s = "http"
    if s == "https":
        s = "http"
    return s


def parse_proxy(line: str, default_type: str = "http") -> Optional[dict]:
    line = (line or "").strip()
    if not line or line.startswith("#"):
        return None
    if "://" in line:
        scheme, rest = line.split("://", 1)
        scheme = _normalize_scheme(scheme)
    else:
        scheme = _normalize_scheme(default_type)
        rest = line
    user = pw = ""
    if "@" in rest:
        auth, hostport = rest.rsplit("@", 1)
        user, _, pw = auth.partition(":")
    else:
        if rest.startswith("["):
            hostport = rest
        else:
            parts = rest.split(":")
            if len(parts) == 4:
                host, port, user, pw = parts
                hostport = f"{host}:{port}"
            else:
                hostport = rest
    if hostport.startswith("["):
        end = hostport.find("]")
        if end == -1:
            return None
        host = hostport[1:end]
        rest2 = hostport[end + 1:]
        if not rest2.startswith(":"):
            return None
        port = rest2[1:]
    else:
        host, sep, port = hostport.rpartition(":")
        if not sep or not host or not port.isdigit():
            return None
    if not port.isdigit() or not (0 < int(port) < 65536):
        return None
    d = {"server": f"{scheme}://{host}:{port}"}
    if user:
        d["username"] = user
    if pw:
        d["password"] = pw
    return d


def parse_proxies(text: str, default_type: str = "http") -> list[dict]:
    return [p for line in text.splitlines()
            if (p := parse_proxy(line, default_type))]


def parse_proxies_with_errors(text: str, default_type: str = "http"):
    valid, invalid = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        p = parse_proxy(line, default_type)
        (valid if p else invalid).append(p if p else line)
    return valid, invalid


# --------------------------------------------------------------------------- #
# Moves book
# --------------------------------------------------------------------------- #

@dataclass
class MovesBook:
    keymap: dict[str, str]
    levels: dict[int, str]
    instructions: str = ""

    @classmethod
    def load(cls, path: str) -> "MovesBook":
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if "keys" not in d or "levels" not in d:
            raise ValueError("missing 'keys' or 'levels' in moves file")
        return cls(
            keymap={k.upper(): v for k, v in d["keys"].items()},
            levels={int(k): v for k, v in d["levels"].items()},
            instructions=d.get("instructions", ""),
        )

    def row(self, level: int) -> str:
        return self.levels.get(level, "")


# --------------------------------------------------------------------------- #
# State
# --------------------------------------------------------------------------- #

class State:
    def __init__(self, total: int):
        self.total = total
        self._next = 0
        self.done = 0
        self.failed = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def claim(self) -> Optional[int]:
        with self.lock:
            if self._next >= self.total or self.stop.is_set():
                return None
            idx = self._next
            self._next += 1
            return idx

    def finish(self, ok: bool = True) -> int:
        with self.lock:
            if ok:
                self.done += 1
            else:
                self.failed += 1
        return self.done

    def request_stop(self):
        self.stop.set()


# --------------------------------------------------------------------------- #
# Utilities
# --------------------------------------------------------------------------- #

def _interruptible_sleep(seconds: float, stop: threading.Event):
    if seconds <= 0:
        return
    end = time.time() + seconds
    while time.time() < end and not stop.is_set():
        time.sleep(min(0.05, max(0, end - time.time())))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# --------------------------------------------------------------------------- #
# Perception
# --------------------------------------------------------------------------- #

_PERCEIVE_JS = r"""() => {
    const out = { buttons: [], dialogs: [], hasCanvas: false,
                  visibleText: '', url: location.href,
                  level: null, moves: null, victory: false,
                  victory_reason: '', canvasRect: null };
    const isVisible = (el) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        const s = getComputedStyle(el);
        if (s.visibility === 'hidden' || s.display === 'none') return false;
        if (parseFloat(s.opacity || '1') < 0.05) return false;
        return true;
    };
    const label = (el) => {
        const t = (el.innerText || el.getAttribute('aria-label') ||
                   el.getAttribute('title') || '').trim();
        return t.replace(/\s+/g, ' ').slice(0, 80);
    };
    const selectors = 'button, [role=button], a, [onclick], ' +
                      'div[class*=btn], div[class*=button], ' +
                      'div[class*=close], span[class*=close], ' +
                      '[aria-label], [class*=skip], [class*=close], ' +
                      '[class*=consent], [id*=consent]';
    const seen = new Set();
    for (const el of document.querySelectorAll(selectors)) {
        if (!isVisible(el)) continue;
        const t = label(el);
        if (!t) continue;
        const key = t.toLowerCase();
        if (seen.has(key)) continue;
        seen.add(key);
        const r = el.getBoundingClientRect();
        out.buttons.push({
            text: t, tag: el.tagName,
            x: Math.round(r.x + r.width / 2),
            y: Math.round(r.y + r.height / 2),
            w: Math.round(r.width), h: Math.round(r.height),
        });
    }
    for (const el of document.querySelectorAll('div, section, dialog')) {
        if (!isVisible(el)) continue;
        const s = getComputedStyle(el);
        const isFixed = s.position === 'fixed' || s.position === 'sticky';
        const z = parseInt(s.zIndex || '0', 10);
        if ((isFixed && z >= 100) || el.tagName === 'DIALOG') {
            const t = (el.innerText || '').trim().slice(0, 200);
            if (t) out.dialogs.push(t);
        }
    }
    const canvas = document.querySelector('canvas');
    out.hasCanvas = !!canvas;
    if (canvas) {
        const r = canvas.getBoundingClientRect();
        out.canvasRect = {x: r.x, y: r.y, w: r.width, h: r.height};
    }
    const bodyText = (document.body && document.body.innerText || '');
    out.visibleText = bodyText.slice(0, 800);

    const patterns = [/level\s*(\d{1,2})/i, /lv\.?\s*(\d{1,2})/i,
                      /stage\s*(\d{1,2})/i];
    for (const re of patterns) {
        const m = bodyText.match(re);
        if (m) { out.level = parseInt(m[1], 10); break; }
    }
    if (out.level === null) {
        const slash = bodyText.match(/\b(\d{1,2})\s*\/\s*50\b/);
        if (slash) out.level = parseInt(slash[1], 10);
    }

    const moveRe = /moves?\s*[:\-]?\s*(\d{1,3})/i;
    const mm = bodyText.match(moveRe);
    if (mm) out.moves = parseInt(mm[1], 10);
    else {
        const alt = bodyText.match(/\b(\d{1,3})\s*moves?\b/i);
        if (alt) out.moves = parseInt(alt[1], 10);
    }

    const victoryPhrases = [
        'victory', 'you win', 'you won', 'level complete',
        'all levels complete', 'congratulations', 'congrats',
        'game complete', 'campaign complete', 'all 50 levels',
    ];
    const isVictoryModal = (el) => {
        const txt = (el.innerText || '').trim().toLowerCase();
        if (!txt || txt.length > 300) return false;
        if (!victoryPhrases.some(p => txt === p || txt.startsWith(p))) {
            return false;
        }
        const r = el.getBoundingClientRect();
        if (r.width < 120 || r.height < 40) return false;
        const s = getComputedStyle(el);
        const isDialog = el.tagName === 'DIALOG' ||
                         el.getAttribute('role') === 'dialog';
        const isFixed = s.position === 'fixed' || s.position === 'absolute';
        return isDialog || isFixed || r.top < window.innerHeight * 0.6;
    };

    for (const el of document.querySelectorAll(
            'div, section, dialog, h1, h2, h3, [role=dialog], ' +
            '[class*=victory], [class*=win], [class*=complete]')) {
        if (!isVisible(el)) continue;
        if (isVictoryModal(el)) {
            out.victory = true;
            out.victory_reason = 'modal: ' +
                (el.innerText || '').trim().slice(0, 60);
            break;
        }
    }
    if (!out.victory && out.level !== null && out.level > 50) {
        out.victory = true;
        out.victory_reason = 'level > 50';
    }
    return out;
}"""


class Perception:
    def __init__(self, frames_data: list[dict]):
        self.frames = frames_data
        self.buttons: list[dict] = []
        self.dialogs: list[str] = []
        self.has_canvas = False
        self.canvas_rect: Optional[dict] = None
        self.urls: list[str] = []
        self.text_blob = ""
        self.level: Optional[int] = None
        self.moves: Optional[int] = None
        self.victory = False
        self.victory_reason = ""

        for i, fd in enumerate(frames_data):
            if not fd:
                continue
            self.urls.append(fd.get("url", ""))
            self.has_canvas = self.has_canvas or bool(fd.get("hasCanvas"))
            if self.canvas_rect is None and fd.get("canvasRect"):
                self.canvas_rect = fd["canvasRect"]
            self.dialogs.extend(fd.get("dialogs", []))
            for b in fd.get("buttons", []):
                b = dict(b)
                b["frame_index"] = i
                self.buttons.append(b)
            self.text_blob += " " + (fd.get("visibleText") or "")
            if self.level is None and fd.get("level") is not None:
                self.level = fd["level"]
            if self.moves is None and fd.get("moves") is not None:
                self.moves = fd["moves"]
            if fd.get("victory") and not self.victory:
                self.victory = True
                self.victory_reason = fd.get("victory_reason", "")
        self.text_blob = self.text_blob.lower()

    def find(self, texts: Iterable[str], exclude: Iterable[str] = ()) -> Optional[dict]:
        want = [_norm(t) for t in texts]
        bad = {_norm(t) for t in exclude}
        for b in self.buttons:
            t = _norm(b["text"])
            if t in bad:
                continue
            for w in want:
                if t == w or (len(w) >= 3 and w in t):
                    return b
        return None

    def has_text(self, texts: Iterable[str]) -> bool:
        return any(_norm(t) in self.text_blob for t in texts)


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #

_CLICK_TEXT_JS = """(texts) => {
    const want = texts.map(t => t.toLowerCase());
    const els = [...document.querySelectorAll(
        'button, [role=button], a, [onclick], ' +
        'div[class*=btn], div[class*=button], div[class*=close], ' +
        'span[class*=close], [aria-label], [class*=skip], [class*=close], ' +
        '[class*=consent], [id*=consent]'
    )];
    const norm = s => (s || '').trim().toLowerCase().replace(/\\s+/g, ' ');
    const isVisible = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        const s = getComputedStyle(el);
        return s.visibility !== 'hidden' && s.display !== 'none' &&
               parseFloat(s.opacity || '1') >= 0.05;
    };
    const t = els.find(e => isVisible(e) &&
        want.includes(norm(e.innerText || e.getAttribute('aria-label') || '')));
    if (t) { t.scrollIntoView({block: 'center'}); t.click(); return true; }
    return false;
}"""


def _click_text_in_frame(frame: Frame, texts: Iterable[str]) -> bool:
    try:
        return bool(frame.evaluate(_CLICK_TEXT_JS, list(texts)))
    except Exception:
        return False


def _click_at(frame: Frame, x: int, y: int) -> bool:
    js = """([x, y]) => {
        const el = document.elementFromPoint(x, y);
        if (!el) return false;
        el.click();
        return true;
    }"""
    try:
        if frame.evaluate(js, [x, y]):
            return True
    except Exception:
        pass
    try:
        frame.click("body", position={"x": x, "y": y}, timeout=2000)
        return True
    except Exception:
        return False


def _press_escape(page: Page) -> bool:
    try:
        page.keyboard.press("Escape")
        return True
    except Exception:
        return False


def _perceive(page: Page) -> Perception:
    data = []
    for fr in page.frames:
        try:
            data.append(fr.evaluate(_PERCEIVE_JS))
        except Exception:
            data.append({})
    return Perception(data)


def _game_frames(page: Page) -> list[Frame]:
    out = []
    for fr in page.frames:
        try:
            info = fr.evaluate("""() => ({
                canvas: !!document.querySelector('canvas'),
                url: location.href
            })""")
        except Exception:
            continue
        if info.get("canvas") or "sandbox/game" in info.get("url", ""):
            out.append(fr)
    return out


# --------------------------------------------------------------------------- #
# Popup resolver
# --------------------------------------------------------------------------- #

def resolve_blockers(page: Page, state: State,
                     log: Optional[Callable[[str], None]] = None,
                     budget: float = 25.0,
                     allow_ad_click: bool = False) -> int:
    deadline = time.time() + budget
    actions = 0
    while time.time() < deadline and not state.stop.is_set():
        p = _perceive(page)

        consent_clicked = False
        for consent_text in ("Consent", "Accept all", "Accept", "I agree",
                             "Agree", "Allow all", "Got it"):
            b = p.find([consent_text], exclude=NEVER_CLICK)
            if b:
                fr = page.frames[b["frame_index"]]
                if _click_at(fr, b["x"], b["y"]) or \
                        _click_text_in_frame(fr, [consent_text]):
                    actions += 1
                    consent_clicked = True
                    if log:
                        log(f"   ↳ consent popup: clicked '{b['text']}'")
                    _interruptible_sleep(random.uniform(0.8, 1.4), state.stop)
                    break
        if consent_clicked:
            continue

        if any("personal data" in d.lower() or "consent to use" in d.lower()
               for d in p.dialogs):
            try:
                vp = page.viewport_size or {"width": 1366, "height": 768}
                cx = int(vp["width"] * 0.65)
                cy = int(vp["height"] * 0.85)
                page.mouse.click(cx, cy)
                actions += 1
                if log:
                    log("   ↳ consent popup: clicked by position fallback")
                _interruptible_sleep(1.0, state.stop)
                continue
            except Exception:
                pass

        if allow_ad_click:
            b = p.find(["watch an ad for 1 hint"])
            if b:
                fr = page.frames[b["frame_index"]]
                if _click_text_in_frame(fr, ["Watch an ad for 1 hint"]):
                    actions += 1
                    if log:
                        log("   ↳ clicked 'Watch an ad for 1 hint'")
                    _interruptible_sleep(random.uniform(0.8, 1.4), state.stop)
                    continue

        clicked = False
        for text in DISMISS_TEXTS:
            if text == "watch an ad for 1 hint" and not allow_ad_click:
                continue
            if text == "consent":
                continue
            b = p.find([text], exclude=NEVER_CLICK)
            if b:
                fr = page.frames[b["frame_index"]]
                if _click_at(fr, b["x"], b["y"]) or \
                        _click_text_in_frame(fr, [text]):
                    actions += 1
                    clicked = True
                    if log:
                        log(f"   ↳ dismissed popup via '{text}'")
                    _interruptible_sleep(random.uniform(0.6, 1.1), state.stop)
                    break
        if clicked:
            continue
        if p.dialogs:
            if _press_escape(page):
                actions += 1
                if log:
                    log("   ↳ pressed Escape to close overlay")
                _interruptible_sleep(0.6, state.stop)
                continue
        break
    return actions


# --------------------------------------------------------------------------- #
# Rewarded-ad handling
# --------------------------------------------------------------------------- #

def _ad_still_playing_text(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in AD_WAIT_TEXTS)


def _focus_game(page: Page) -> Optional[Frame]:
    frames = _game_frames(page) or page.frames
    for fr in frames:
        try:
            loc = fr.locator("canvas").first
            if loc.count():
                box = loc.bounding_box()
                if box:
                    hx = box["x"] + min(40, box["width"] * 0.05)
                    hy = box["y"] + min(24, box["height"] * 0.04)
                    page.mouse.click(hx, hy)
                else:
                    loc.click(timeout=3000)
                try:
                    fr.evaluate(
                        "() => { window.focus();"
                        " if (document.body && document.body.focus)"
                        "   document.body.focus(); }")
                except Exception:
                    pass
                return fr
        except Exception:
            continue
    try:
        page.locator("iframe").first.click(timeout=3000)
    except Exception:
        pass
    return (frames[0] if frames else None)


def _refocus_play_zone(page: Page, state: State,
                       log: Optional[Callable[[str], None]] = None,
                       trace: Optional[LevelTrace] = None):
    fr = _focus_game(page)
    if fr is None:
        return
    try:
        box = fr.locator("canvas").first.bounding_box()
    except Exception:
        box = None
    if box:
        hx = box["x"] + min(40, box["width"] * 0.05)
        hy = box["y"] + min(24, box["height"] * 0.04)
        try:
            page.mouse.click(hx, hy)
            _interruptible_sleep(0.15, state.stop)
        except Exception:
            pass
    try:
        fr.evaluate("() => { window.focus();"
                    " if (document.body && document.body.focus)"
                    "   document.body.focus(); }")
    except Exception:
        pass
    if trace is not None:
        trace.focus_clicks += 1
    _interruptible_sleep(0.35, state.stop)
    if log:
        log("   🖱️ re-focused play zone (HUD click)")


def _handle_rewarded_ad(page: Page, state: State,
                        log: Callable[[str], None],
                        cfg: BotConfig,
                        trace: Optional[LevelTrace] = None) -> bool:
    original_page = page
    ad_pages: list[Page] = []

    def on_new_page(pg: Page):
        ad_pages.append(pg)

    try:
        original_page.context.on("page", on_new_page)
    except Exception:
        pass

    start = time.time()
    close_clicked = False
    saw_ad = False
    last_log = 0.0

    while time.time() - start < cfg.ad_max_wait and not state.stop.is_set():
        pages_to_check: list[Page] = []
        if ad_pages:
            pages_to_check.extend(ad_pages)
        pages_to_check.append(original_page)

        p_combined_buttons: list[tuple[Page, dict]] = []
        combined_dialogs: list[str] = []
        combined_text = ""
        for pg in pages_to_check:
            try:
                if pg.is_closed():
                    continue
            except Exception:
                continue
            try:
                pd = _perceive(pg)
            except Exception:
                continue
            for b in pd.buttons:
                p_combined_buttons.append((pg, b))
            combined_dialogs.extend(pd.dialogs)
            combined_text += " " + pd.text_blob

        if not saw_ad:
            if ad_pages or combined_dialogs or \
                    any("ad" in t.lower() for t in combined_dialogs) or \
                    any(k in combined_text for k in
                        ("rewarded", "advertisement", "watch ad",
                         "ad will close", "skip ad", "ad in")):
                saw_ad = True
                log("   📺 ad detected")

        if _ad_still_playing_text(combined_text):
            if time.time() - last_log > 3:
                log("   ⏳ ad playing — waiting for close button…")
                last_log = time.time()
            _interruptible_sleep(0.8, state.stop)
            continue

        close_hit: Optional[tuple[Page, dict]] = None
        for pg, b in p_combined_buttons:
            label = _norm(b["text"])
            if "watch an ad" in label:
                continue
            for want in AD_CLOSE_TEXTS:
                if label == want or (len(want) >= 3 and want in label):
                    close_hit = (pg, b)
                    break
            if close_hit:
                break

        if close_hit:
            pg, b = close_hit
            try:
                fr = pg.frames[b["frame_index"]]
            except Exception:
                fr = None
            clicked = False
            if fr is not None:
                clicked = _click_at(fr, b["x"], b["y"]) or \
                          _click_text_in_frame(fr, [b["text"]])
            if clicked:
                close_clicked = True
                log(f"   ✅ clicked ad close button '{b['text']}'")
                _interruptible_sleep(random.uniform(1.0, 1.8), state.stop)
                break

        if ad_pages and time.time() - start > 8 and not close_clicked:
            for pg in ad_pages:
                try:
                    if not pg.is_closed():
                        pg.keyboard.press("Escape")
                except Exception:
                    pass

        _interruptible_sleep(0.7, state.stop)

    for pg in ad_pages:
        try:
            if not pg.is_closed():
                pg.close()
        except Exception:
            pass
    try:
        original_page.bring_to_front()
    except Exception:
        pass

    if not state.stop.is_set():
        _wait_for_canvas(original_page, state, timeout=8.0)
        resolve_blockers(original_page, state, log=None, budget=4.0)
        _refocus_play_zone(original_page, state, log, trace)

    if trace is not None:
        trace.ad_closed = close_clicked
        trace.event("ad closed" if close_clicked else "ad close missing")
    return close_clicked


# --------------------------------------------------------------------------- #
# HINT -> ad flow
# --------------------------------------------------------------------------- #

def _stage_hint(page: Page, state: State,
                log: Callable[[str], None],
                budget: float = 25.0) -> bool:
    deadline = time.time() + budget
    while time.time() < deadline and not state.stop.is_set():
        resolve_blockers(page, state, log=None, budget=3.0)
        for fr in _game_frames(page) or page.frames:
            if _click_text_in_frame(fr, ["Hint"]):
                log("   ↳ HINT clicked")
                return True
        _interruptible_sleep(0.6, state.stop)
    return False


def _stage_watch_ad(page: Page, state: State,
                    log: Callable[[str], None],
                    budget: float = 20.0) -> bool:
    deadline = time.time() + budget
    while time.time() < deadline and not state.stop.is_set():
        p = _perceive(page)
        b = p.find(["watch an ad for 1 hint", "watch ad", "watch video"])
        if b:
            fr = page.frames[b["frame_index"]]
            if _click_at(fr, b["x"], b["y"]) or \
                    _click_text_in_frame(fr, [b["text"]]):
                log(f"   ↳ clicked '{b['text']}'")
                return True
        resolve_blockers(page, state, log=None, budget=2.5,
                         allow_ad_click=False)
        _interruptible_sleep(0.6, state.stop)
    return False


def use_hint(page: Page, state: State, log: Callable[[str], None],
             cfg: Optional[BotConfig] = None,
             trace: Optional[LevelTrace] = None) -> bool:
    cfg = cfg or BotConfig()
    if trace is not None:
        trace.hint_used = True
        trace.event("HINT requested")
    if not _stage_hint(page, state, log, budget=20.0):
        if trace is not None:
            trace.event("HINT button not found")
        return False
    if not _stage_watch_ad(page, state, log, budget=15.0):
        if trace is not None:
            trace.event("ad button not found")
        return False
    log("   ⏳ waiting for rewarded ad…")
    if trace is not None:
        trace.event("watching ad")
    closed = _handle_rewarded_ad(page, state, log, cfg, trace)
    if not closed:
        log("   ⚠ ad close button never appeared — continuing anyway")
    _refocus_play_zone(page, state, log, trace)
    _interruptible_sleep(random.uniform(1.2, 2.0), state.stop)
    return True


# --------------------------------------------------------------------------- #
# Free-play for "hint_ad" mode
# --------------------------------------------------------------------------- #

def _free_play_seconds(page: Page, state: State, seconds: int,
                       log: Callable[[str], None]):
    log(f"🎮 free play for {seconds}s")
    try:
        _focus_game(page)
    except Exception:
        pass
    end = time.time() + seconds
    last_log = time.time()
    while time.time() < end and not state.stop.is_set():
        try:
            key = random.choice(_MOVE_KEYS)
            page.keyboard.press(key)
        except Exception:
            try:
                _focus_game(page)
            except Exception:
                pass
        _interruptible_sleep(random.uniform(0.08, 0.2), state.stop)
        if time.time() - last_log > 45:
            elapsed = int(time.time() - (end - seconds))
            log(f"   ⏱ free play {elapsed}s / {seconds}s")
            last_log = time.time()


# --------------------------------------------------------------------------- #
# Level solver
# --------------------------------------------------------------------------- #

def _press_letter(page: Page, keymap: dict[str, str], letter: str) -> bool:
    key = keymap.get(letter.upper())
    if not key:
        return False
    for attempt in range(2):
        try:
            page.keyboard.press(key)
            return True
        except Exception:
            if attempt == 0:
                time.sleep(0.05)
            continue
    return False


def _wait_for_moves_advance(page: Page, prev_moves: Optional[int],
                            state: State, timeout: float = 1.8
                            ) -> tuple[bool, Optional[int], float]:
    t0 = time.time()
    if prev_moves is None:
        _interruptible_sleep(0.12, state.stop)
        try:
            p = _perceive(page)
            return True, p.moves, time.time() - t0
        except Exception:
            return True, None, time.time() - t0
    deadline = t0 + timeout
    while time.time() < deadline and not state.stop.is_set():
        try:
            p = _perceive(page)
            if p.victory:
                return True, p.moves, time.time() - t0
            if p.moves is not None and p.moves > prev_moves:
                return True, p.moves, time.time() - t0
        except Exception:
            pass
        _interruptible_sleep(0.06, state.stop)
    try:
        p = _perceive(page)
        return False, p.moves, time.time() - t0
    except Exception:
        return False, None, time.time() - t0


def _press_enter(page: Page) -> bool:
    try:
        page.keyboard.press("Enter")
        return True
    except Exception:
        return False


def _wait_for_next_level(page: Page, state: State, prev_level: Optional[int],
                         timeout: float = 8.0) -> tuple[bool, Optional[int]]:
    if prev_level is None:
        _interruptible_sleep(1.0, state.stop)
        return True, _perceive(page).level
    deadline = time.time() + timeout
    while time.time() < deadline and not state.stop.is_set():
        p = _perceive(page)
        if p.victory:
            return True, p.level
        if p.level is not None and p.level > prev_level:
            return True, p.level
        _interruptible_sleep(0.3, state.stop)
    return False, _perceive(page).level


def _wait_for_counter_ready(page: Page, state: State,
                            timeout: float = 2.0) -> Optional[int]:
    deadline = time.time() + timeout
    while time.time() < deadline and not state.stop.is_set():
        try:
            p = _perceive(page)
            if p.moves is not None:
                return p.moves
        except Exception:
            pass
        _interruptible_sleep(0.1, state.stop)
    return None


def _replay_row(page: Page, book: MovesBook, row: str, level: int,
                state: State, log: Callable[[str], None],
                cfg: BotConfig,
                trace: Optional[LevelTrace] = None) -> bool:
    log(f"   ↻ replaying level {level} row ({len(row)} moves)")
    if trace is not None:
        trace.replays += 1
        trace.event("replay started", detail=f"len={len(row)}")
    _refocus_play_zone(page, state, log, trace)
    _press_letter(page, book.keymap, "R")
    _interruptible_sleep(0.6, state.stop)
    prev_moves = _wait_for_counter_ready(page, state, timeout=3.0)
    if prev_moves is None:
        log("   ⚠ move counter unreadable before replay")
        return False
    for i, letter in enumerate(row):
        if state.stop.is_set():
            return False
        if not _press_letter(page, book.keymap, letter):
            _log_error(log, "solve_levels",
                       detail=f"unknown key '{letter}' at level {level}")
            return False
        advanced, new_moves, elapsed = _wait_for_moves_advance(
            page, prev_moves, state)
        if trace is not None:
            trace.add_wait(elapsed)
            trace.event(f"replay move {i+1} '{letter}'",
                        **({"from": prev_moves, "to": new_moves,
                            "wait_s": round(elapsed, 3)}
                           if advanced else {"detail": "no advance"}))
        if not advanced:
            log(f"   ↳ no counter advance at move {i+1}/{len(row)}")
            return False
        prev_moves = new_moves
        _interruptible_sleep(random.uniform(0.03, 0.08), state.stop)
    return True


def solve_levels(page: Page, book: MovesBook, cfg: BotConfig,
                 state: State, log: Callable[[str], None],
                 worker_id: int = 0,
                 target_level: int = 50,
                 deadline_ts: Optional[float] = None) -> bool:
    _focus_game(page)

    p0 = _perceive(page)
    log(f"   🔎 level={p0.level} moves={p0.moves} canvas={p0.has_canvas} "
        f"dialogs={len(p0.dialogs)} buttons={len(p0.buttons)} "
        f"victory={p0.victory}({p0.victory_reason})")
    if p0.dialogs:
        log(f"   🔎 dialog texts: {p0.dialogs[:2]}")
    log(f"   🔎 visible text: {p0.text_blob[:200]!r}")

    if p0.victory:
        log(f"🏆 Victory screen reached! ({p0.victory_reason})")
        return True

    level = p0.level or 1
    if p0.level is None:
        log("   ⚠ level number not detected — assuming 1")

    while not state.stop.is_set() and level <= target_level:
        if deadline_ts is not None and time.time() >= deadline_ts:
            log(f"⏱ per-run play time reached at level {level} — stopping run")
            return True

        p = _perceive(page)
        if p.victory:
            log(f"🏆 Victory screen reached! ({p.victory_reason})")
            return True

        if p.dialogs and not p.has_canvas:
            resolve_blockers(page, state, log=log, budget=6.0)
            p = _perceive(page)
            if p.level is not None:
                level = p.level

        if cfg.mode == "reach_level" and level >= target_level:
            log(f"🎯 Reached target level {target_level} — stopping")
            return True

        row = book.row(level)
        if not row:
            _log_error(log, "solve_levels",
                       detail=f"no move row for level {level}")
            return False

        counter = _wait_for_counter_ready(page, state, timeout=3.0)
        if counter is None:
            _log_error(log, "solve_levels",
                       detail=f"move counter unreadable at level {level} — "
                              f"aborting this window")
            return False

        trace = LevelTrace(level, row, worker_id=worker_id) \
            if cfg.trace_success else None
        log(f"🎯 Level {level}: {len(row)} moves (moves={counter})")
        if trace is not None:
            trace.moves_start = counter
            trace.event("start level", **{"from": counter})

        start_time = time.time()
        _refocus_play_zone(page, state, None, trace)
        prev_moves = _wait_for_counter_ready(page, state, timeout=2.0)
        if prev_moves is None:
            _log_error(log, "solve_levels",
                       detail=f"counter lost after focus at level {level}")
            return False

        stuck = False
        for i, letter in enumerate(row):
            if state.stop.is_set():
                return False
            if deadline_ts is not None and time.time() >= deadline_ts:
                log(f"⏱ per-run play time reached mid-level {level} — stopping")
                return True
            if time.time() - start_time > cfg.max_seconds_per_level:
                log(f"   ⚠ level {level} timed out — using HINT fallback")
                if trace is not None:
                    trace.timeouts += 1
                    trace.event("level timeout")
                use_hint(page, state, log, cfg, trace)
                if not _replay_row(page, book, row, level, state, log, cfg,
                                   trace):
                    log(f"   ⚠ still stuck after HINT at level {level}")
                    if trace is not None:
                        trace.stuck_retries += 1
                    stuck = True
                break

            ok = _press_letter(page, book.keymap, letter)
            if not ok:
                _log_error(log, "solve_levels",
                           detail=f"unknown key '{letter}' at level {level}")
                stuck = True
                break
            advanced, new_moves, elapsed = _wait_for_moves_advance(
                page, prev_moves, state)
            if trace is not None:
                trace.add_wait(elapsed)
            if not advanced:
                log(f"   ↳ no counter advance at move {i+1}/{len(row)} — "
                    f"HINT + re-click + replay")
                if trace is not None:
                    trace.event(f"move {i+1} '{letter}' no advance",
                                detail=f"prev={prev_moves} now={new_moves}",
                                wait_s=round(elapsed, 3))
                use_hint(page, state, log, cfg, trace)
                if not _replay_row(page, book, row, level, state, log, cfg,
                                   trace):
                    log(f"   ⚠ still stuck after HINT at level {level}")
                    if trace is not None:
                        trace.stuck_retries += 1
                    stuck = True
                break
            prev_moves = new_moves
            if trace is not None:
                trace.advanced += 1
                trace.event(f"move {i+1} '{letter}'",
                            **{"from": prev_moves - 1 if prev_moves else 0,
                               "to": new_moves,
                               "wait_s": round(elapsed, 3)})
            _interruptible_sleep(random.uniform(0.03, 0.08), state.stop)

        if stuck:
            if trace is not None:
                trace.event("level failed")
                trace.save()
            _log_error(log, "solve_levels",
                       detail=f"stuck on level {level}, giving up this window")
            return False

        _interruptible_sleep(random.uniform(0.8, 1.6), state.stop)
        p2 = _perceive(page)
        if p2.victory and level >= target_level:
            if trace is not None:
                trace.moves_end = p2.moves
                trace.cleared = True
                trace.event("victory screen")
                trace.log_summary(log)
                trace.save()
            log(f"🏆 Victory screen reached! ({p2.victory_reason})")
            return True

        _press_enter(page)
        moved, new_level = _wait_for_next_level(page, state, level, timeout=8.0)
        if not moved:
            resolve_blockers(page, state, log=log, budget=6.0)
            _press_enter(page)
            moved, new_level = _wait_for_next_level(page, state, level,
                                                    timeout=6.0)
        if new_level is None or new_level <= level:
            log(f"   ⚠ level didn't advance from {level} — using HINT")
            if trace is not None:
                trace.event("level did not advance", detail=f"new={new_level}")
            use_hint(page, state, log, cfg, trace)
            _press_enter(page)
            moved, new_level = _wait_for_next_level(page, state, level,
                                                    timeout=8.0)
            if new_level is not None and new_level > level:
                level = new_level
            else:
                if trace is not None:
                    trace.event("stuck after Enter+HINT")
                    trace.save()
                _log_error(log, "solve_levels",
                           detail=f"stuck on level {level}, "
                                  f"new_level={new_level}")
                return False
        else:
            if trace is not None:
                trace.moves_end = _perceive(page).moves
                trace.cleared = True
                trace.event("level clear → Enter → next level",
                            detail=f"{level}→{new_level}")
                trace.log_summary(log)
                trace.save()
            level = new_level

        if cfg.hint_every_n_levels and level % cfg.hint_every_n_levels == 0:
            log(f"   ℹ periodic HINT at level {level}")
            use_hint(page, state, log, cfg)
            _refocus_play_zone(page, state, log)

    p_end = _perceive(page)
    if cfg.mode == "reach_level" and level >= target_level:
        log(f"🎯 Reached target level {target_level}")
        return True
    if p_end.level is not None and p_end.level > target_level:
        log(f"🏆 Completed up to level {target_level}!")
        return True
    if p_end.victory:
        log(f"🏆 Victory screen reached! ({p_end.victory_reason})")
        return True
    log(f"   ℹ solver reached level {level} (target={target_level})")
    return p_end.victory


# --------------------------------------------------------------------------- #
# One browser window attempt
# --------------------------------------------------------------------------- #

class PlanStage:
    OPEN = "OPEN"
    BLOCKERS = "DISMISS_BLOCKERS"
    PLAY = "PLAY"
    SOLVE = "SOLVE_LEVELS"
    DONE = "DONE"


def _open_and_run(browser: Browser, cfg: BotConfig, proxy: Optional[dict],
                  state: State, wid: int, attempt_i: int,
                  log: Callable[[str], None],
                  book: MovesBook) -> tuple[bool, bool]:
    pstr = proxy["server"] if proxy else "direct"
    w, h = random.choice(VIEWPORTS)
    context = None
    stage = PlanStage.OPEN
    try:
        context = browser.new_context(
            viewport={"width": w, "height": h},
            user_agent=random.choice(USER_AGENTS),
            locale=random.choice(LOCALES),
            timezone_id=random.choice(TIMEZONES),
            proxy=proxy,
            ignore_https_errors=True,
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        context.add_init_script(STEALTH_JS)
        page = context.new_page()

        stage = PlanStage.OPEN
        log(f"[W{wid}] opening game (attempt {attempt_i}, proxy={pstr})…")
        page.goto(cfg.url, wait_until="domcontentloaded",
                  timeout=cfg.nav_timeout_ms)
        _interruptible_sleep(random.uniform(1.0, 2.0), state.stop)
        if state.stop.is_set():
            return False, False

        stage = PlanStage.BLOCKERS
        log(f"[W{wid}] clearing popups / consent…")
        resolve_blockers(page, state, log=log, budget=cfg.blocker_budget)
        if not _wait_for_canvas(page, state, timeout=cfg.canvas_timeout_s):
            p = _perceive(page)
            _log_error(log, "do_play/BLOCKERS",
                       detail=f"game canvas never appeared. "
                              f"urls={p.urls[:3]} has_canvas={p.has_canvas} "
                              f"dialogs={p.dialogs[:2]}")
            return False, False
        resolve_blockers(page, state, log=log, budget=8.0)
        _refocus_play_zone(page, state, log)

        deadline_ts = (time.time() + cfg.play_time_seconds
                       if cfg.play_time_seconds and cfg.play_time_seconds > 0
                       else None)
        if deadline_ts:
            log(f"[W{wid}] per-run play time limit: "
                f"{cfg.play_time_seconds}s")

        # ---- MODE: hint_ad ------------------------------------------------
        if cfg.mode == "hint_ad":
            stage = PlanStage.PLAY
            play_s = cfg.hint_ad_play_seconds
            if cfg.play_time_seconds and cfg.play_time_seconds > 0:
                play_s = cfg.play_time_seconds
            _free_play_seconds(page, state, play_s, log)
            log(f"[W{wid}] triggering HINT → ad…")
            ok = use_hint(page, state, log, cfg)
            if ok:
                log(f"[W{wid}] ✅ HINT + ad completed")
                return True, False
            _log_error(log, "hint_ad",
                       detail="could not complete HINT/ad flow")
            return False, False

        # ---- MODE: full or reach_level -----------------------------------
        stage = PlanStage.SOLVE
        target = cfg.final_level if cfg.mode == "full" else cfg.target_level
        won = solve_levels(page, book, cfg, state, log, worker_id=wid,
                           target_level=target, deadline_ts=deadline_ts)
        if won:
            log(f"[W{wid}] 🏆 mode '{cfg.mode}' completed "
                f"(target={target})")
        else:
            log(f"[W{wid}] ❌ solver got stuck — will continue free-play if time remains")

        # Keep playing until the full PLAY_TIME is reached
        if deadline_ts is not None:
            remaining = deadline_ts - time.time()
            if remaining > 5 and not state.stop.is_set():
                log(f"[W{wid}] ⏱ {remaining:.0f}s left — continuing free play to reach full play time")
                _free_play_seconds(page, state, int(remaining), log)
                log(f"[W{wid}] ✅ full play time reached")
        return True, False

    except Exception as e:
        msg = str(e).splitlines()[0] if str(e) else ""
        if stage == PlanStage.OPEN and (
                "ERR_TIMED_OUT" in msg or "ERR_CONNECTION" in msg or
                "ERR_PROXY" in msg or "Timeout" in msg or
                "net::" in msg):
            return False, True
        _log_error(log, f"do_play/{stage}", exc=e,
                   detail=f"worker={wid} proxy={pstr}")
        return False, False
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass


def _wait_for_canvas(page: Page, state: State, timeout: float = 35.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline and not state.stop.is_set():
        p = _perceive(page)
        if p.has_canvas:
            return True
        resolve_blockers(page, state, budget=6.0)
        _interruptible_sleep(0.5, state.stop)
    return False


# --------------------------------------------------------------------------- #
# Worker / campaign
# --------------------------------------------------------------------------- #

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
]


def _launch(p, cfg: BotConfig) -> Browser:
    return p.chromium.launch(headless=cfg.headless, args=_LAUNCH_ARGS)


def worker(wid: int, cfg: BotConfig, state: State,
           log: Callable[[str], None],
           progress: Callable[[int, int], None],
           book: MovesBook, pool: ProxyPool):
    with sync_playwright() as p:
        browser: Optional[Browser] = None
        while not state.stop.is_set():
            idx = state.claim()
            if idx is None:
                break
            try:
                if browser is None or not browser.is_connected():
                    browser = _launch(p, cfg)
            except Exception as e:
                _log_error(log, "worker/launch", exc=e,
                           detail=f"worker={wid} headless={cfg.headless}")
                state.finish(ok=False)
                progress(state.done, state.total)
                continue

            won = False
            restarts = 0
            proxy_cursor = idx

            while not state.stop.is_set():
                proxy = pool.next(proxy_cursor)
                proxy_cursor += 1
                if proxy is None and cfg.proxies:
                    if proxy_cursor > 0:
                        log(f"[W{wid}] 🌐 all proxies dead → direct connection")
                    proxy = None

                win, nav_failed = _open_and_run(
                    browser, cfg, proxy, state, wid, proxy_cursor, log, book)

                if win:
                    won = True
                    pool.mark_ok(proxy)
                    break

                if nav_failed:
                    fails = pool.mark_failed(proxy)
                    pstr = proxy["server"] if proxy else "direct"
                    alive = pool.alive_count()
                    log(f"[W{wid}] ⚠ proxy {pstr} failed "
                        f"({fails}/{cfg.max_proxy_failures}) — "
                        f"alive proxies left: {alive}")
                    if fails >= cfg.max_proxy_failures:
                        log(f"[W{wid}] ⛔ dropping proxy {pstr}")
                    if proxy is None and pool.alive_count() == 0:
                        _log_error(log, "worker/OPEN",
                                   detail=f"all {len(cfg.proxies)} proxies "
                                          f"failed and direct failed")
                        break
                    continue

                if not cfg.restart_on_stuck:
                    break
                restarts += 1
                if restarts > cfg.max_restarts:
                    _log_error(log, "worker/restart",
                               detail=f"gave up after {restarts} restarts")
                    break
                log(f"[W{wid}] 🔁 opening a new window and restarting "
                    f"(restart {restarts}/{cfg.max_restarts})")
                _interruptible_sleep(random.uniform(1.0, 2.0), state.stop)

            if not won:
                try:
                    if browser is not None:
                        browser.close()
                except Exception:
                    pass
                browser = None

            state.finish(ok=won)
            progress(state.done, state.total)
            _interruptible_sleep(random.uniform(0.5, 2.0), state.stop)

        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


def run_bot(cfg: BotConfig,
            log: Callable[[str], None] = print,
            progress: Callable[[int, int], None] = lambda done, total: None,
            state: Optional[State] = None) -> State:
    state = state or State(cfg.total_plays)
    log(f"🛠  mode={cfg.mode} target={cfg.target_level} "
        f"final={cfg.final_level} play_time={cfg.play_time_seconds}s "
        f"hint_ad_s={cfg.hint_ad_play_seconds}")

    book = None
    if cfg.mode in ("full", "reach_level"):
        try:
            book = MovesBook.load(cfg.moves_file)
        except Exception as e:
            _log_error(log, "run_bot/load_moves", exc=e,
                       detail=f"path={cfg.moves_file!r}")
            state.finish(ok=False)
            progress(state.done, state.total)
            return state
        log(f"📖 Loaded {len(book.levels)} levels from "
            f"{os.path.basename(cfg.moves_file)}")
    else:
        book = MovesBook(keymap={}, levels={})

    pool = ProxyPool(cfg.proxies, max_failures=cfg.max_proxy_failures)
    if cfg.proxies:
        log(f"🌐 Proxy pool: {len(cfg.proxies)} proxies "
            f"(drop after {cfg.max_proxy_failures} failures, "
            f"will try ALL before falling back to direct)")
    else:
        log("🌐 Proxy pool: empty → direct connection")
    if cfg.trace_success and cfg.mode != "hint_ad":
        log(f"📝 Success trace file: {TRACE_FILE}")

    n_workers = max(1, min(10, int(cfg.parallel)))
    threads = []
    for wid in range(1, n_workers + 1):
        t = threading.Thread(
            target=worker,
            args=(wid, cfg, state, log, progress, book, pool),
            daemon=True,
            name=f"playgama-worker-{wid}",
        )
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    dead = pool.dead_servers()
    if dead:
        log(f"⛔ Dead proxies dropped: {len(dead)}/{len(cfg.proxies)}")
    return state


# --------------------------------------------------------------------------- #
# Entrypoint (GitHub Actions reads env vars here)
# --------------------------------------------------------------------------- #

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name, "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def build_config_from_env() -> BotConfig:
    proxies_raw = os.environ.get("PROXIES", "")
    ptype = os.environ.get("PROXY_TYPE", "http").strip().lower() or "http"
    proxies = parse_proxies(proxies_raw, ptype)

    mode = os.environ.get("BOT_MODE", "full").strip().lower() or "full"
    if mode not in ("full", "reach_level", "hint_ad"):
        mode = "full"

    moves_file = os.environ.get("MOVES_FILE", MOVES_FILE)
    if not os.path.isabs(moves_file):
        moves_file = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  moves_file)

    cfg = BotConfig(
        url=os.environ.get("GAME_URL", GAME_URL),
        total_plays=max(1, _env_int("TOTAL_RUNS", 1)),
        parallel=max(1, min(10, _env_int("PARALLEL", 1))),
        headless=_env_bool("HEADLESS", True),
        proxies=proxies,
        default_proxy_type=ptype,
        moves_file=moves_file,
        hint_every_n_levels=_env_int("HINT_EVERY", 10),
        mode=mode,
        target_level=_env_int("TARGET_LEVEL", 10),
        hint_ad_play_seconds=_env_int("HINT_AD_SECONDS", 780),
        play_time_seconds=_env_int("PLAY_TIME", 780),
        nav_timeout_ms=_env_int("NAV_TIMEOUT_MS", 60_000),
        trace_success=_env_bool("TRACE", True),
    )
    return cfg


if __name__ == "__main__":
    cfg = build_config_from_env()
    print(f"🚀 GitHub Actions run: mode={cfg.mode} "
          f"runs={cfg.total_plays} parallel={cfg.parallel} "
          f"play_time={cfg.play_time_seconds}s "
          f"proxies={len(cfg.proxies)} headless={cfg.headless}")
    run_bot(cfg, log=print,
            progress=lambda d, t: print(f"progress {d}/{t}"))
    print("✅ GitHub Actions run finished")
