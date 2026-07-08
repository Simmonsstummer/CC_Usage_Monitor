#!/usr/bin/env python3
"""
CC Usage Monitor — Desktop Widget
Cross-platform (Windows / macOS)

Source: official Anthropic API response headers
  anthropic-ratelimit-unified-* headers

Install:  pip install pystray pillow
Run:      python claude_widget.py          (with console)
          pythonw claude_widget.py         (Windows, no console)
          python3 claude_widget.py         (macOS/Linux)
"""

import json, os, sys, time, math, threading, subprocess
import urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, date, timedelta
import tkinter as tk

try:
    import pystray
    from PIL import Image, ImageDraw, ImageFont
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

# ── Config ────────────────────────────────────────────────────────────────────
TOKEN_POLL_INTERVAL = 5      # seconds between JSONL reads
API_POLL_INTERVAL   = 300    # seconds between API calls (5 min — each call uses quota)
SESSION_HOURS       = 5
CLAUDE_DIR          = Path.home() / ".claude" / "projects"
CREDS_PATH          = Path.home() / ".claude" / ".credentials.json"

BG="0D1117"; BG2="161B22"; BG3="1C2128"; ACCENT="FF6B35"; FG="E6EDF3"
FG_DIM="586069"; FG_MID="8B949E"; C_GREEN="3FB950"; C_YELLOW="E3B341"
C_RED="F85149"; FONT="Consolas"
BG=f"#{BG}"; BG2=f"#{BG2}"; BG3=f"#{BG3}"; ACCENT=f"#{ACCENT}"; FG=f"#{FG}"
FG_DIM=f"#{FG_DIM}"; FG_MID=f"#{FG_MID}"; C_GREEN=f"#{C_GREEN}"
C_YELLOW=f"#{C_YELLOW}"; C_RED=f"#{C_RED}"
W=300; H=270; COMPACT_H=36; BAR_H=14

def fmt_tokens(n):
    if n >= 1_000_000: return f"{n/1_000_000:.2f}M"
    if n >= 1_000:     return f"{n/1_000:.1f}k"
    return str(n)

def fmt_countdown(s):
    if s <= 0: return "NOW"
    h = int(s // 3600); m = int((s % 3600) // 60); sc = int(s % 60)
    if h > 0: return f"{h}h {m:02d}m"
    return f"{m}:{sc:02d}"

def fmt_days(s):
    if s <= 0: return "NOW"
    d = int(s // 86400); h = int((s % 86400) // 3600)
    if d > 0: return f"{d}d {h}h"
    return fmt_countdown(s)

def pct_color(pct):
    if pct < 0.70: return C_GREEN
    if pct < 0.90: return C_YELLOW
    return C_RED

# ── Official source: Anthropic API headers ────────────────────────────────────
def _load_credentials():
    if CREDS_PATH.exists():
        return json.loads(CREDS_PATH.read_text())
    if sys.platform == "darwin":
        r = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout.strip())
    raise FileNotFoundError("Claude Code credentials not found (file or Keychain)")

def fetch_api_data():
    try:
        token = _load_credentials()["claudeAiOauth"]["accessToken"]
        body  = json.dumps({
            "model": "claude-haiku-4-5-20251001",
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "hi"}]
        }).encode()
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={"Authorization": f"Bearer {token}",
                     "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            h = {k.lower(): v for k, v in r.headers.items()}
            g = lambda k, d=0.0: float(h.get(k, d))
            return {
                "session_pct":    g("anthropic-ratelimit-unified-5h-utilization"),
                "weekly_pct":     g("anthropic-ratelimit-unified-7d-utilization"),
                "reset_ts":       g("anthropic-ratelimit-unified-5h-reset"),
                "status":         h.get("anthropic-ratelimit-unified-5h-status", "unknown"),
                "overage_pct":    g("anthropic-ratelimit-unified-overage-utilization"),
                "overage_status": h.get("anthropic-ratelimit-unified-overage-status", "unknown"),
                "overage_reset":  g("anthropic-ratelimit-unified-overage-reset"),
                "weekly_reset":   g("anthropic-ratelimit-unified-7d-reset"),
                "weekly_status":  h.get("anthropic-ratelimit-unified-7d-status", "unknown"),
                "fetched_at":     time.time(),
            }
    except Exception as e:
        return {"error": str(e)}

# ── Secondary source: JSONL token counts ──────────────────────────────────────
class TokenData:
    def __init__(self):
        self.session_input = self.session_output = 0
        self.today_input   = self.today_output   = 0
        self.last_activity = None

def _parse_ts(ts):
    if not ts: return None
    try: return datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None)
    except: return None

def read_tokens():
    d = TokenData()
    if not CLAUDE_DIR.exists(): return d
    files = list(CLAUDE_DIR.rglob("*.jsonl"))
    if not files: return d
    files.sort(key=lambda p: p.stat().st_mtime)
    latest = files[-1]
    d.last_activity = datetime.fromtimestamp(latest.stat().st_mtime)
    today_str      = date.today().isoformat()
    window_cutoff  = datetime.utcnow() - timedelta(hours=SESSION_HOURS)
    for fpath in files:
        try: lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except: continue
        is_latest = (fpath == latest)
        for line in lines:
            line = line.strip()
            if not line: continue
            try: obj = json.loads(line)
            except: continue
            if obj.get("type") != "assistant": continue
            inp = int(obj.get("inputTokens", 0) or 0)
            out = int(obj.get("outputTokens", 0) or 0)
            if not inp and not out:
                u   = (obj.get("message") or {}).get("usage") or {}
                inp = (int(u.get("input_tokens", 0) or 0) +
                       int(u.get("cache_creation_input_tokens", 0) or 0))
                out = int(u.get("output_tokens", 0) or 0)
            ts = obj.get("timestamp", "")
            if ts.startswith(today_str):
                d.today_input += inp; d.today_output += out
            if is_latest:
                entry_dt = _parse_ts(ts)
                if entry_dt and entry_dt >= window_cutoff:
                    d.session_input += inp; d.session_output += out
    return d

# ── Tray icon ─────────────────────────────────────────────────────────────────
def _load_font(size):
    if sys.platform == "darwin":
        paths = [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial Bold.ttf",
        ]
    else:
        paths = [
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    for p in paths:
        try: return ImageFont.truetype(p, size)
        except: pass
    try:    return ImageFont.load_default(size=size)
    except TypeError: return ImageFont.load_default()

def _make_tray_icon(pct, col_hex, flash=False):
    S   = 64
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d   = ImageDraw.Draw(img)
    d.rectangle([0, 0, S-1, S-1], fill=(50,18,5,220) if flash else (14,20,30,220))
    cx = cy = S // 2
    arm = S // 2 - 4
    for deg in range(0, 180, 30):
        rad = math.radians(deg)
        dx, dy = arm * math.cos(rad), arm * math.sin(rad)
        d.line([(cx-dx, cy-dy), (cx+dx, cy+dy)], fill=(255,107,53,90), width=10)
    ch = col_hex.lstrip("#")
    cr, cg, cb = int(ch[0:2],16), int(ch[2:4],16), int(ch[4:6],16)
    txt = str(int(min(pct, 1.0) * 100))
    fs  = 46 if len(txt) < 3 else 34
    fnt = _load_font(fs)
    try:
        bbox = d.textbbox((0, 0), txt, font=fnt)
        tw, th = bbox[2]-bbox[0], bbox[3]-bbox[1]
        d.text(((S-tw)//2 - bbox[0], (S-th)//2 - bbox[1]), txt, fill=(cr,cg,cb,255), font=fnt)
    except Exception:
        d.text((S//2-14, S//2-16), txt, fill=(cr,cg,cb,255))
    return img

# ── Widget ────────────────────────────────────────────────────────────────────
class ClaudeWidget:
    def __init__(self):
        self.root       = tk.Tk()
        self.tokens     = TokenData()
        self.api        = None
        self.tray_icon  = None
        self.compact    = False
        self.pinned     = True
        self._dx = self._dy = self._pp = 0
        self._setup_window()
        self._build_ui()
        self._start_token_thread()
        self._start_api_thread()
        if HAS_TRAY: self._start_tray()
        self.root.after(200, self._tick)

    def _setup_window(self):
        r = self.root
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-alpha", 0.96)
        r.config(bg=BG)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        if sys.platform == "darwin":
            r.geometry(f"{W}x{H}+{sw-W-20}+40")        # top-right, below menu bar
        else:
            r.geometry(f"{W}x{H}+{sw-W-20}+{sh-H-52}") # bottom-right, above taskbar
        r.bind("<Escape>", lambda e: self._quit())

    def _drag_start(self, e):
        self._dx = e.x_root - self.root.winfo_x()
        self._dy = e.y_root - self.root.winfo_y()
    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root-self._dx}+{e.y_root-self._dy}")

    def _build_ui(self):
        # ── Title bar ──────────────────────────────────────────────────────────
        tb = tk.Frame(self.root, bg=BG2, height=28)
        tb.pack(fill=tk.X); tb.pack_propagate(False)
        for w in (tb, self.root):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>",     self._drag_move)
            w.bind("<Double-Button-1>", self._toggle_compact)
            w.bind("<Button-3>",      self._show_menu)
        lf = tk.Frame(tb, bg=BG2); lf.pack(side=tk.LEFT, padx=8, pady=6)
        self.dot = tk.Canvas(lf, width=8, height=8, bg=BG2, highlightthickness=0)
        self.dot.pack(side=tk.LEFT, padx=(0,6))
        self.dot.create_oval(1,1,7,7, fill=ACCENT, outline="", tags="dot")
        tk.Label(lf, text="◆ CLAUDE CODE", fg=ACCENT, bg=BG2, font=(FONT,9,"bold")).pack(side=tk.LEFT)
        self.title_pct = tk.Label(tb, text="", fg=FG_MID, bg=BG2, font=(FONT,9))
        self.title_pct.pack(side=tk.LEFT, padx=6)
        xb = tk.Label(tb, text="✕", fg=FG_DIM, bg=BG2, font=(FONT,10), padx=8, cursor="hand2")
        xb.pack(side=tk.RIGHT, pady=4)
        xb.bind("<Button-1>", lambda e: self._quit())
        xb.bind("<Enter>",    lambda e: xb.config(fg=C_RED))
        xb.bind("<Leave>",    lambda e: xb.config(fg=FG_DIM))

        # ── Body ───────────────────────────────────────────────────────────────
        self.body = tk.Frame(self.root, bg=BG, padx=10)
        self.body.pack(fill=tk.BOTH, expand=True, pady=4)

        # SESSION 5h
        tk.Label(self.body, text="SESSION  5h", fg=FG_DIM, bg=BG, font=(FONT,7)).pack(anchor="w", pady=(4,0))
        r1 = tk.Frame(self.body, bg=BG); r1.pack(fill=tk.X)
        self.lbl_sc = tk.Label(r1, text="--", fg=ACCENT, bg=BG, font=(FONT,15,"bold"))
        self.lbl_sc.pack(side=tk.LEFT)
        st = tk.Frame(r1, bg=BG); st.pack(side=tk.RIGHT)
        self.lbl_si = tk.Label(st, text="IN   ---", fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_si.pack(anchor="e")
        self.lbl_so = tk.Label(st, text="OUT  ---", fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_so.pack(anchor="e")

        bf = tk.Frame(self.body, bg=BG, pady=5); bf.pack(fill=tk.X)
        BAR_W = W - 20
        self.bcanv = tk.Canvas(bf, width=BAR_W, height=BAR_H, bg=BG3,
                               highlightthickness=1, highlightbackground=BG2, bd=0)
        self.bcanv.pack(fill=tk.X)
        self.bcanv.create_rectangle(0,0,0,BAR_H, fill=C_GREEN, outline="", tags="fill")
        self.bcanv.create_line(int(BAR_W*0.90), 0, int(BAR_W*0.90), BAR_H,
                               fill=BG, width=1, dash=(2,2))

        bl = tk.Frame(self.body, bg=BG); bl.pack(fill=tk.X)
        self.lbl_pct = tk.Label(bl, text="0%",         fg=C_GREEN, bg=BG, font=(FONT,8,"bold")); self.lbl_pct.pack(side=tk.LEFT)
        self.lbl_src = tk.Label(bl, text="connecting…",fg=FG_DIM,  bg=BG, font=(FONT,8));        self.lbl_src.pack(side=tk.LEFT, padx=4)
        self.lbl_rst = tk.Label(bl, text="⟳ --:--",   fg=FG_MID,  bg=BG, font=(FONT,8));        self.lbl_rst.pack(side=tk.RIGHT)

        self._div()

        # WEEK 7d
        tk.Label(self.body, text="WEEK  7d", fg=FG_DIM, bg=BG, font=(FONT,7)).pack(anchor="w")
        r2 = tk.Frame(self.body, bg=BG); r2.pack(fill=tk.X)
        self.lbl_wc   = tk.Label(r2, text="--",  fg=FG,     bg=BG, font=(FONT,13,"bold")); self.lbl_wc.pack(side=tk.LEFT)
        self.lbl_wrst = tk.Label(r2, text="",    fg=FG_DIM, bg=BG, font=(FONT,8));         self.lbl_wrst.pack(side=tk.LEFT, padx=(6,0))
        tt = tk.Frame(r2, bg=BG); tt.pack(side=tk.RIGHT)
        self.lbl_ti = tk.Label(tt, text="IN   ---", fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_ti.pack(anchor="e")
        self.lbl_to = tk.Label(tt, text="OUT  ---", fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_to.pack(anchor="e")

        self._div()

        # EXTRA USAGE (billing cycle / overage)
        ov = tk.Frame(self.body, bg=BG); ov.pack(fill=tk.X, pady=(2,2))
        lf2 = tk.Frame(ov, bg=BG); lf2.pack(side=tk.LEFT)
        tk.Label(lf2, text="EXTRA", fg=FG_DIM, bg=BG, font=(FONT,7)).pack(side=tk.LEFT)
        self.lbl_ov    = tk.Label(lf2, text="--", fg=FG_MID, bg=BG, font=(FONT,11,"bold")); self.lbl_ov.pack(side=tk.LEFT, padx=(4,0))
        self.lbl_ov_st = tk.Label(lf2, text="",  fg=FG_DIM, bg=BG, font=(FONT,7));          self.lbl_ov_st.pack(side=tk.LEFT, padx=3)
        self.lbl_ov_rst = tk.Label(ov, text="⟳ --", fg=FG_DIM, bg=BG, font=(FONT,8));       self.lbl_ov_rst.pack(side=tk.RIGHT)

        self._div()

        # Status bar
        bot = tk.Frame(self.body, bg=BG); bot.pack(fill=tk.X, pady=(2,4))
        self.lbl_status = tk.Label(bot, text="",    fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_status.pack(side=tk.LEFT)
        self.lbl_ago    = tk.Label(bot, text="● --",fg=FG_DIM, bg=BG, font=(FONT,8)); self.lbl_ago.pack(side=tk.RIGHT)
        self.lbl_err    = tk.Label(self.body, text="", fg=C_RED, bg=BG, font=(FONT,8),
                                   wraplength=W-20, justify=tk.LEFT)
        self.lbl_err.pack(fill=tk.X)

    def _div(self):
        cv = tk.Canvas(self.body, height=1, bg=BG, highlightthickness=0)
        cv.pack(fill=tk.X, pady=(5,2))
        cv.create_line(0,0,W,0, fill=BG2)

    def _tick(self):
        tok = self.tokens
        api = self.api

        if api and "session_pct" in api:
            # Session
            pct = min(1.0, api["session_pct"]); col = pct_color(pct)
            self.lbl_sc.config(text=f"{int(pct*100)}%", fg=col)
            self.title_pct.config(text=f"{int(pct*100)}%", fg=col)
            self.lbl_pct.config(text=f"{int(pct*100)}%", fg=col)
            self.lbl_src.config(text="API ✓", fg=C_GREEN)
            self.lbl_err.config(text="")
            BAR_W = W - 20
            fw = max(0, int(BAR_W * pct))
            self.bcanv.coords("fill", 0, 0, fw, BAR_H)
            self.bcanv.itemconfig("fill", fill=col)
            flash = pct >= 0.90 and int(time.time()*2) % 2 == 0
            self.bcanv.config(highlightbackground=col if flash else BG2)
            ri = max(0.0, api["reset_ts"] - time.time()) if api.get("reset_ts") else None
            if ri is not None:
                rc = C_RED if ri < 600 else (C_YELLOW if ri < 1800 else FG_DIM)
                self.lbl_rst.config(text=f"{'⚠ ' if ri<600 else '⟳ '}{fmt_countdown(ri)}", fg=rc)
            else:
                self.lbl_rst.config(text="⟳ --:--", fg=FG_DIM)

            # Weekly
            wp = min(1.0, api["weekly_pct"])
            self.lbl_wc.config(text=f"{int(wp*100)}%", fg=pct_color(wp))
            wr = api.get("weekly_reset", 0)
            if wr:
                wri = max(0.0, wr - time.time())
                self.lbl_wrst.config(text=f"⟳ {fmt_days(wri)}", fg=FG_DIM)

            # Overage / Extra usage
            op = min(1.0, api.get("overage_pct", 0))
            ocol = pct_color(op) if op > 0.01 else FG_MID
            self.lbl_ov.config(text=f"{int(op*100)}%", fg=ocol)
            ost = api.get("overage_status", "")
            ostcol = C_RED if ost=="hard_limited" else (C_YELLOW if ost=="soft_limited" else FG_DIM)
            self.lbl_ov_st.config(text=f"● {ost}" if ost else "", fg=ostcol)
            orst = api.get("overage_reset", 0)
            if orst:
                ori = max(0.0, orst - time.time())
                self.lbl_ov_rst.config(text=f"⟳ {fmt_days(ori)}", fg=FG_DIM)

            # Session status
            st = api.get("status", "")
            scol = C_RED if st=="hard_limited" else (C_YELLOW if st=="soft_limited" else FG_DIM)
            self.lbl_status.config(text=f"● {st}", fg=scol)

        elif api and "error" in api:
            self.lbl_src.config(text="API err", fg=C_YELLOW)
            self.lbl_err.config(text=api["error"][:60])
        else:
            self.lbl_src.config(text="connecting…", fg=FG_DIM)

        # Token counts from JSONL
        self.lbl_si.config(text=f"IN  {fmt_tokens(tok.session_input):>6}")
        self.lbl_so.config(text=f"OUT {fmt_tokens(tok.session_output):>6}")
        self.lbl_ti.config(text=f"IN  {fmt_tokens(tok.today_input):>6}")
        self.lbl_to.config(text=f"OUT {fmt_tokens(tok.today_output):>6}")

        # Last activity
        if tok.last_activity:
            ago = (datetime.now() - tok.last_activity).total_seconds()
            if ago < 60:   self.lbl_ago.config(text=f"● {int(ago)}s ago",      fg=C_GREEN)
            elif ago<3600: self.lbl_ago.config(text=f"● {int(ago/60)}m ago",   fg=C_YELLOW)
            else:          self.lbl_ago.config(text=f"● {int(ago/3600)}h ago", fg=FG_DIM)

        # Dot pulse animation
        t = math.sin(self._pp / 20 * math.pi * 2) * 0.5 + 0.5
        r = int(0xFF*(0.75+0.25*t)); g = int(0x6B*(0.6+0.4*t)); b = int(0x35*(0.5+0.5*t))
        self.dot.itemconfig("dot", fill=f"#{r:02x}{g:02x}{b:02x}")
        self._pp += 1

        # Tray icon update
        if self.tray_icon and HAS_TRAY:
            if self.api and "session_pct" in self.api:
                tp     = min(1.0, self.api["session_pct"])
                tcol   = pct_color(tp)
                tflash = tp >= 0.90 and int(time.time()*2) % 2 == 0
            else:
                tp, tcol, tflash = 0.0, C_GREEN, False
            self.tray_icon.icon  = _make_tray_icon(tp, tcol, tflash)
            self.tray_icon.title = self._tray_tooltip()

        self.root.after(1000, self._tick)

    def _start_token_thread(self):
        def loop():
            while True:
                self.tokens = read_tokens(); time.sleep(TOKEN_POLL_INTERVAL)
        threading.Thread(target=loop, daemon=True).start()

    def _start_api_thread(self):
        def loop():
            while True:
                self.api = fetch_api_data(); time.sleep(API_POLL_INTERVAL)
        threading.Thread(target=loop, daemon=True).start()

    def _toggle_compact(self, e=None):
        self.compact = not self.compact
        g = self.root.geometry().split("+")
        if self.compact:
            self.body.pack_forget()
            self.root.geometry(f"{W}x{COMPACT_H}+{g[1]}+{g[2]}")
        else:
            self.body.pack(fill=tk.BOTH, expand=True, pady=4)
            self.root.geometry(f"{W}x{H}+{g[1]}+{g[2]}")

    def _open_claude_dir(self):
        p = str(CLAUDE_DIR.parent)
        if sys.platform == "darwin":
            subprocess.Popen(["open", p])
        elif sys.platform == "win32":
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open", p])

    def _show_menu(self, e):
        m = tk.Menu(self.root, tearoff=0, bg=BG2, fg=FG,
                    activebackground=ACCENT, activeforeground=BG, font=(FONT,9))
        m.add_command(label="⟳  Refresh API",
                      command=lambda: threading.Thread(
                          target=lambda: setattr(self, "api", fetch_api_data()),
                          daemon=True).start())
        m.add_command(label="⇔  Toggle compact", command=self._toggle_compact)
        m.add_command(label="📌 Unpin" if self.pinned else "📌 Pin", command=self._toggle_pin)
        if HAS_TRAY:
            m.add_command(label="⬇  Hide to tray", command=self._toggle_widget)
        m.add_separator()
        m.add_command(label="📂 Open .claude/", command=self._open_claude_dir)
        m.add_separator()
        m.add_command(label="✕  Quit", command=self._quit)
        m.post(e.x_root, e.y_root)

    def _toggle_pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)

    def _tray_tooltip(self):
        if not self.api or "session_pct" not in self.api:
            return "CC Usage Monitor\nConnecting…"
        p5  = int(min(self.api["session_pct"],  1.0) * 100)
        p7  = int(min(self.api["weekly_pct"],   1.0) * 100)
        po  = int(min(self.api.get("overage_pct", 0), 1.0) * 100)
        ri  = max(0.0, self.api["reset_ts"] - time.time()) if self.api.get("reset_ts") else None
        rst = fmt_countdown(ri) if ri is not None else "--"
        st  = self.api.get("status", "")
        return f"CC Usage Monitor\n5h: {p5}%  ⟳ {rst}\n7d: {p7}%  Extra: {po}%\n● {st}"

    def _toggle_widget(self):
        if self.root.state() == "withdrawn": self.root.deiconify()
        else: self.root.withdraw()

    def _start_tray(self):
        def toggle(icon, item): self.root.after(0, self._toggle_widget)
        def refresh(icon, item):
            threading.Thread(target=lambda: setattr(self, "api", fetch_api_data()), daemon=True).start()
        def quit_(icon, item): icon.stop(); self.root.after(0, self._quit)
        icon = pystray.Icon(
            "ClaudeWidget",
            _make_tray_icon(0.0, C_GREEN),
            "CC Usage Monitor",
            menu=pystray.Menu(
                pystray.MenuItem("Show / Hide widget", toggle, default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("⟳ Refresh API", refresh),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("✕ Quit", quit_),
            )
        )
        self.tray_icon = icon
        if sys.platform == "darwin":
            # macOS: run_detached() avoids the main-thread conflict with tkinter
            try:
                icon.run_detached()
            except Exception:
                self.tray_icon = None  # fallback: no tray (pystray < 0.19 on macOS)
        else:
            threading.Thread(target=icon.run, daemon=True).start()

    def _quit(self):
        self.root.destroy(); sys.exit(0)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    print("CC Usage Monitor — source: Anthropic API headers")
    ClaudeWidget().run()
