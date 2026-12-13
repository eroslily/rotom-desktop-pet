"""Rotom desktop pet: a small always-on-top window that reacts to Claude Code.

States (written by rotom_event.py through hooks) and the GIF played for each:
    idle     rotom_idle.gif     gentle loop
    working  rotom_working.gif  sparks and focus
    done     rotom_happy.gif    happy, tinted yellow; stays until the session's next event
    ask      rotom_asking.gif   shows a "?" until you click it

A speech bubble above Rotom shows Claude's last message (or the question it
asked). It follows the most recently active Claude Code session, or the one
picked by clicking Rotom. It hides
after BUBBLE_SECONDS with no updates, fading out during the last 1.5 seconds.

Controls:
    drag the pet         move it (position is remembered)
    click Rotom          next session (colour and last message); one session: ack ask
    click the bubble     hide the bubble until the next message
    right-click or Esc   close

Startup closes any other copy of this script, so only one pet runs.
Runs fully locally: no network calls, no model calls, no tokens.
"""
import base64
import ctypes
import io
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

ROOT = Path.home() / ".claude" / "rotom"
STATE = ROOT / "state.json"
POS = ROOT / "pos.json"
CLOSE_REQUEST = ROOT / "close.request"   # create this file to make the pet close with its outro
SPRITE_DIR = Path.home() / "Pictures" / "Rotom"
LOCK_PORT = 47613        # bound while the pet runs, so a second copy exits

SPRITES = {
    "idle": "rotom_idle.gif",
    "working": "rotom_working.gif",
    "done": "rotom_happy.gif",
    "ask": "rotom_asking.gif",
}
# prototype 2.0 (smooth loops and transitions), built by prototype_v2\make_v2.py
V2_DIR = ROOT / "prototype_v2" / "out"
V2_FILE = {
    "idle": "rotom_idle_v2.gif",
    "working": "rotom_working_v2.gif",
    "done": "rotom_happy_v2.gif",
    "ask": "rotom_asking_v2.gif",
}
V2_NAME = {"idle": "idle", "working": "working", "done": "happy", "ask": "asking"}  # file names in transitions
V2_FRAME_MS = 28            # 36 fps; the source clips run at 12 fps, so a loop keeps the original speed
# sprite packs (made by comfy-pet-animator): folders with a pack.json. Each folder in
# packs\ is a pet you can pick with a right-click; the choice is kept in pet.json.
# The older single pack folder (pack\, or ROTOM_PACK) is offered too.
PACKS_DIR = ROOT / "packs"
PACK_DIR = Path(os.environ.get("ROTOM_PACK", str(ROOT / "pack")))
CHOICE = ROOT / "pet.json"
BUILTIN = "rotom"           # id of the built-in Rotom sprites
PACK_STATES = ("idle", "working", "done", "ask")

KEY = "#010101"          # colour made transparent on the window
BUBBLE_H = 96            # space above the sprite for the speech bubble
TAIL_H = 10
BUBBLE_BG = "#1f2335"       # dark slate, close to the Windows dark surfaces
BUBBLE_BORDER = "#0a0c14"   # dark outline, darker than the bubble background
BUBBLE_TEXT = "#ffffff"     # white text, easy to read on dark
BUBBLE_FONT_PX = 12         # about 9 pt
BUBBLE_SECONDS = 15         # the bubble hides after this long with no updates
BUBBLE_FADE_SECONDS = 1.5   # the last 1.5 seconds of that time fade out (2x faster)
FADE_TICK_MS = 50           # bubble fade check while the bubble is visible
FADE_IDLE_TICK_MS = 250     # slower check while it is hidden
FRAME_MS = 200              # frame time of the v1 fallback sprites (v2 uses its GIF timing)
YELLOW_STATES = {"done"}    # states whose sprite is tinted yellow
YELLOW_SHADOW = "#3d2e00"   # darkest colour of the yellow ramp (outlines, shadows)
YELLOW_MID = "#f5c400"      # mid-brightness colour of the ramp (Rotom's body)
YELLOW_LIGHT = "#fff6b0"    # brightest colour of the ramp (highlights, screen)
POLL_MS = 250
TASK_POLL_SECONDS = 5       # how often the background-task count is refreshed
CLAUDE_GONE_CHECKS = 2      # the pet closes after this many checks with no Claude (about 10 s)
NO_WINDOW = 0x08000000      # Windows flag: start child processes without a console window
SCREEN_X = 111              # centre of the white screen on Rotom's body
SCREEN_Y_BELOW_HEAD = 118   # its height below the top of Rotom's head
# Progress bar under Rotom (data from the progreso-tareas mod and background jobs)
PROGRESS_DIR = Path.home() / ".claude" / "progreso"
PROGRESS_POLL_SECONDS = 1.0     # how often the progress files are read
PROGRESS_Y = 234                # top of the bar, from the top of the sprite (Rotom ends near 231)
PROGRESS_W = 184
PROGRESS_H = 18
PROGRESS_FILL = "#f5c400"       # Rotom yellow while working
PROGRESS_DONE = "#3ddc84"       # green when finished
PROGRESS_JOB_DONE_SECONDS = 120 # a finished background job stays visible this long
PROGRESS_JOB_STALE_SECONDS = 1800  # a background job not updated for this long is ignored


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def stop_other_pets() -> list[int]:
    """Close every other rotom_pet.py process so only this copy keeps running."""
    # Exclude this process and its parent: a python launcher may start the real
    # interpreter as a child, and both would show rotom_pet.py in their command line.
    mine = f"{os.getpid()},{os.getppid()}"
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
        "Where-Object { $_.CommandLine -like '*rotom_pet.py*' -and "
        f"$_.ProcessId -notin @({mine}) }} | ForEach-Object {{ $_.ProcessId }}"
    )
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=20,
                                creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return []
    closed = []
    for line in result.stdout.split():
        if line.isdigit():
            pid = int(line)
            try:
                os.kill(pid, signal.SIGTERM)  # on Windows this ends the process
                closed.append(pid)
            except OSError:
                pass
    return closed


def serve_lock(sock: socket.socket) -> None:
    """Accept and close probe connections, so the lock port never stays blocked.

    Without this, the listen backlog fills after one probe and later probes time out,
    which makes a running pet look stopped.
    """
    while True:
        try:
            conn, _ = sock.accept()
            conn.close()
        except OSError:
            return


def acquire_lock():
    """Bind a local port; if it is taken, another pet is already running."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
        sock.listen(1)
        return sock
    except OSError:
        sock.close()
        return None


TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def process_table() -> list[tuple[int, int, str]]:
    """(pid, parent pid, exe name) for every running process, read directly from Windows.

    Reading the snapshot in-process is far cheaper than starting PowerShell.
    """
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap is None or snap == ctypes.c_void_p(-1).value:
        return []
    rows = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            rows.append((entry.th32ProcessID, entry.th32ParentProcessID,
                         entry.szExeFile.lower()))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)
    return rows


def count_background_tasks(rows=None) -> int | None:
    """Approximate number of background tasks and monitors Claude Code is running.

    Counts the child processes of every claude.exe, leaving out MCP servers
    (their executable names contain "mcp"). Returns None if the table is unreadable.
    """
    if rows is None:
        rows = process_table()
    if not rows:
        return None
    claude_ids = {pid for pid, _, name in rows if name == "claude.exe"}
    return sum(1 for _, parent, name in rows
               if parent in claude_ids and "mcp" not in name)


def claude_running(rows) -> bool:
    return any(name == "claude.exe" for _, _, name in rows)


def pil_frames(path: Path) -> list[Image.Image]:
    """Every frame of an animated GIF as RGBA."""
    return [f.convert("RGBA") for f in ImageSequence.Iterator(Image.open(path))]


def tops_of(frames: list[Image.Image]) -> list[int]:
    """Top row of Rotom's visible pixels in each frame."""
    tops = []
    for f in frames:
        box = f.getchannel("A").getbbox()
        tops.append(box[1] if box else 0)
    return tops


def pack_label(folder: Path) -> str:
    """Menu name of a pack: its "name" in pack.json, else the folder name."""
    name = load_json(folder / "pack.json", {}).get("name") or folder.name
    return str(name)[:1].upper() + str(name)[1:]


def pet_choices() -> dict[str, tuple[str, Path | None]]:
    """Every pet that can be shown: id -> (menu label, pack folder or None for Rotom)."""
    pets: dict[str, tuple[str, Path | None]] = {BUILTIN: ("Rotom", None)}
    if PACKS_DIR.is_dir():
        for d in sorted(PACKS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if (d / "pack.json").exists() and d.name != BUILTIN:
                pets[d.name] = (pack_label(d), d)
    if (PACK_DIR / "pack.json").exists():
        pets["@pack"] = (pack_label(PACK_DIR), PACK_DIR)
    return pets


def initial_pet() -> str:
    """Pet to show on start: ROTOM_PACK, else the saved choice, else the old pack folder, else Rotom."""
    pets = pet_choices()
    if os.environ.get("ROTOM_PACK") and "@pack" in pets:
        return "@pack"
    saved = load_json(CHOICE, {}).get("pet")
    if saved in pets:
        return saved
    return "@pack" if "@pack" in pets else BUILTIN


def load_pack(folder: Path):
    """Return (loops, transitions, frame_ms, options) from folder/pack.json, or None.

    pack.json: {"frame_ms", "states": {state: file}, "transitions": {"a>b": file},
    optional "pet": {"tint_done", "screen_x", "screen_y_below_head", "show_count"}}.
    Files can be animated WebP (full alpha) or GIF.
    """
    manifest_path = folder / "pack.json"
    if not manifest_path.exists():
        return None
    try:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not all(st in m["states"] for st in PACK_STATES):
            raise ValueError(f"pack.json needs the states {', '.join(PACK_STATES)}")
        loops = {st: pil_frames(folder / m["states"][st]) for st in PACK_STATES}
        transitions = {}
        for key, name in m.get("transitions", {}).items():
            a, b = key.split(">")
            if a in loops and b in loops and (folder / name).exists():
                transitions[(a, b)] = pil_frames(folder / name)
        return loops, transitions, int(m.get("frame_ms", 62)), m.get("pet", {})
    except Exception as e:  # a broken pack falls back to the built-in sprites
        log_error(f"sprite pack {folder} ignored: {e!r}")
        return None


def fit_frames(frames: list[Image.Image], size: tuple[int, int]) -> list[Image.Image]:
    """Scale frames to fit size (aspect kept, bottom centred), if they differ."""
    if not frames or frames[0].size == size:
        return frames
    out = []
    for f in frames:
        img = ImageOps.contain(f, size)
        canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        canvas.paste(img, ((size[0] - img.width) // 2, size[1] - img.height))
        out.append(canvas)
    return out


def build_pet(pet_id: str, size: tuple[int, int] | None = None) -> dict:
    """Load a pet's clips (PIL only, safe in a background thread).

    Unknown or broken packs fall back to the built-in Rotom sprites.
    """
    folder = pet_choices().get(pet_id, (None, None))[1]
    pack = load_pack(folder) if folder else None
    if pack:
        loops, transitions, frame_ms, opts = pack
    else:
        pet_id = BUILTIN
        (loops, transitions, frame_ms), opts = load_sprite_sets(), {}
    for state, frames in loops.items():
        if not frames:
            raise SystemExit(f"No frames found for state {state}")
    if size:
        loops = {st: fit_frames(fr, size) for st, fr in loops.items()}
        transitions = {k: fit_frames(fr, size) for k, fr in transitions.items()}
    yellow = YELLOW_STATES if opts.get("tint_done", True) else set()
    clip = lambda frames: (frames, tops_of(frames))   # frames + head top row per frame
    # yellow states have a second, tinted clip; it is used only while the
    # background task count is 0 or unknown
    return {
        "id": pet_id,
        "frame_ms": frame_ms,
        "yellow_states": yellow,
        "screen_x": opts.get("screen_x", SCREEN_X),
        "screen_y": opts.get("screen_y_below_head", SCREEN_Y_BELOW_HEAD),
        "show_count": bool(opts.get("show_count", True)),   # task number on the sprite
        "clips": {st: clip(fr) for st, fr in loops.items()},
        "clips_yellow": {st: clip([yellow_of(f) for f in fr]) for st, fr in loops.items() if st in yellow},
        "trans_clips": {k: clip(fr) for k, fr in transitions.items()},
        "trans_yellow": {(a, b): clip(blend_yellow(fr, a, b, yellow)) for (a, b), fr in transitions.items()
                         if a in yellow or b in yellow},
        "pil_idle": [f.convert("RGBA") for f in loops["idle"]],   # for the Poke Ball animation
    }


def load_sprite_sets():
    """Return (loops, transitions, frame_ms).

    Uses the prototype 2.0 files in prototype_v2\\out when they are all present:
    smooth loops at their own GIF timing, plus a transition clip for each pair of
    states. Otherwise falls back to the original sprites with no transitions.
    """
    if all((V2_DIR / name).exists() for name in V2_FILE.values()):
        loops = {state: pil_frames(V2_DIR / name) for state, name in V2_FILE.items()}
        transitions = {}
        for a in V2_FILE:
            for b in V2_FILE:
                path = V2_DIR / "transitions" / f"{V2_NAME[a]}_to_{V2_NAME[b]}.gif"
                if a != b and path.exists():
                    transitions[(a, b)] = pil_frames(path)
        # the GIF stores time in whole centiseconds (28 ms is saved as 20 ms), so use the design value
        return loops, transitions, V2_FRAME_MS
    loops = {state: pil_frames(SPRITE_DIR / name) for state, name in SPRITES.items()}
    return loops, {}, FRAME_MS


def bubble_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("segoeui.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, BUBBLE_FONT_PX)
        except OSError:
            continue
    return ImageFont.load_default(size=BUBBLE_FONT_PX)


def wrap_lines(text: str, font, max_width: int) -> list[str]:
    lines, current = [], ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_bubble(text: str, width: int, font) -> Image.Image:
    """Draw the speech bubble with transparent surroundings (RGBA)."""
    img = Image.new("RGBA", (width, BUBBLE_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    box = (4, 4, width - 4, BUBBLE_H - TAIL_H)
    draw.rounded_rectangle(box, radius=12, fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=2)

    cx = width // 2
    tail = [(cx - 9, BUBBLE_H - TAIL_H - 1), (cx + 9, BUBBLE_H - TAIL_H - 1), (cx, BUBBLE_H - 1)]
    draw.polygon(tail, fill=BUBBLE_BG, outline=BUBBLE_BORDER)
    # hide the outline where the tail joins the box
    draw.rectangle((cx - 8, BUBBLE_H - TAIL_H - 3, cx + 8, BUBBLE_H - TAIL_H + 1), fill=BUBBLE_BG)

    lines = wrap_lines(text, font, width - 28)
    line_h = BUBBLE_FONT_PX + 3
    top = (4 + BUBBLE_H - TAIL_H) / 2 - (len(lines) * line_h) / 2
    for i, line in enumerate(lines):
        x = cx - font.getlength(line) / 2
        draw.text((x, top + i * line_h), line, font=font, fill=BUBBLE_TEXT)
    return img


BALL_R = 56                 # Poke Ball radius in the sprite area (256 px)
BALL_CENTER = (128, 128)
ANIM_MS = 50                # one animation frame
INTRO_FRAMES = 22           # ball appears, opens, Rotom comes out
OUTRO_FRAMES = 22           # Rotom goes back in, ball closes and vanishes


def draw_ball(layer: Image.Image, open_amount: float, scale: float) -> None:
    """Draw a Poke Ball: white bottom, red top that lifts when open, black band, button."""
    cx, cy = BALL_CENTER
    r = BALL_R * scale
    lift = open_amount * r * 0.8
    outline = (30, 30, 30, 255)
    line = max(2, int(r / 14))
    d = ImageDraw.Draw(layer)
    # dark inside of the ball, seen through the gap when it opens (the halves cover it when closed)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(45, 45, 45, 255))
    # bottom half only: a full circle would leave a white half-disc visible where the
    # red top sits when the ball is open
    d.pieslice((cx - r, cy - r, cx + r, cy + r), 0, 180, fill=(250, 250, 250, 255),
               outline=outline, width=line)                                  # bottom half
    d.pieslice((cx - r, cy - r - lift, cx + r, cy + r - lift), 180, 360,
               fill=(220, 40, 40, 255), outline=outline, width=line)         # top half
    d.rectangle((cx - r, cy - r * 0.09, cx + r, cy + r * 0.09), fill=outline)  # band
    br = r * 0.22
    d.ellipse((cx - br, cy - br, cx + br, cy + br), fill=(250, 250, 250, 255),
              outline=outline, width=line)                                   # button


def draw_energy(layer: Image.Image, strength: float, phase: float, size: float = 1.0) -> None:
    """Red energy rays and a glow around the ball, like the beam when a Pokemon is recalled or released.

    size scales everything with the ball, so the energy shrinks with it.
    """
    if strength <= 0 or size <= 0:
        return
    cx, cy = BALL_CENTER
    d = ImageDraw.Draw(layer)
    glow = BALL_R * (0.7 + 0.6 * strength) * size
    d.ellipse((cx - glow, cy - glow, cx + glow, cy + glow),
              fill=(255, 60, 60, int(120 * strength)))
    inner = BALL_R * 0.35 * size
    r1 = BALL_R * (0.9 + 1.1 * strength) * size
    width = max(2, int(BALL_R / 12 * size))
    for i in range(8):
        a = math.radians(i * 45 + phase)
        x0, y0 = cx + math.cos(a) * inner, cy + math.sin(a) * inner
        x1, y1 = cx + math.cos(a) * r1, cy + math.sin(a) * r1
        d.line((x0, y0, x1, y1), fill=(255, 70, 70, int(230 * strength)), width=width)
        tip = 0.15 * BALL_R * size
        d.ellipse((x1 - tip, y1 - tip, x1 + tip, y1 + tip),
                  fill=(255, 150, 150, int(200 * strength)))


def pokeball_frame(sprite: Image.Image, ball_open: float, ball_scale: float,
                   ball_alpha: float, sprite_scale: float, sprite_alpha: float,
                   flash: float, energy: float = 0.0, phase: float = 0.0) -> Image.Image:
    """Compose one animation frame: the ball, red energy, Rotom scaled in or out, and a white flash."""
    out = Image.new("RGBA", sprite.size, (0, 0, 0, 0))

    if ball_alpha > 0 and ball_scale > 0.02:
        ball = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        draw_ball(ball, ball_open, ball_scale)
        ball.putalpha(ball.getchannel("A").point(lambda v: int(v * ball_alpha)))
        out.alpha_composite(ball)

    # energy exists only while the ball is drawn, and shrinks with it: it vanishes on the
    # same frame as the ball
    if energy > 0 and ball_alpha > 0 and ball_scale > 0.02:
        beam = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        draw_energy(beam, energy, phase, size=ball_scale)
        out.alpha_composite(beam)

    if sprite_alpha > 0 and sprite_scale > 0.02:
        size = max(1, int(sprite.width * sprite_scale))
        scaled = sprite.resize((size, size), Image.Resampling.LANCZOS)
        scaled.putalpha(scaled.getchannel("A").point(lambda v: int(v * sprite_alpha)))
        x = BALL_CENTER[0] - size // 2
        y = BALL_CENTER[1] - size // 2
        layer = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        layer.alpha_composite(scaled, dest=(max(0, x), max(0, y)))
        out.alpha_composite(layer)

    if flash > 0:
        glow = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        radius = BALL_R * (0.5 + 1.2 * flash)
        cx, cy = BALL_CENTER
        ImageDraw.Draw(glow).ellipse((cx - radius, cy - radius, cx + radius, cy + radius),
                                     fill=(255, 255, 255, int(200 * flash)))
        out.alpha_composite(glow)
    return out


def intro_state(t: int) -> dict:
    """Ball pops in, opens with a flash and red energy, Rotom grows out, the ball fades."""
    p = dict(ball_scale=1.0, ball_open=0.0, ball_alpha=1.0,
             sprite_scale=0.0, sprite_alpha=0.0, flash=0.0,
             energy=0.0, phase=t * 18)
    if t < 8:
        p["ball_scale"] = 0.3 + 0.7 * t / 7
    elif t < 12:
        p["ball_open"] = (t - 7) / 4
        p["flash"] = (12 - t) / 4
        p["energy"] = 0.5 + 0.5 * (t - 8) / 3          # energy builds as the ball opens
    else:
        k = min(1.0, (t - 11) / 8)
        p["ball_open"] = 1.0
        p["sprite_scale"] = 0.1 + 0.9 * k
        p["sprite_alpha"] = min(1.0, (t - 11) / 3)
        p["ball_alpha"] = max(0.0, 1 - k)
        p["energy"] = max(0.0, 1 - (t - 12) / 6)        # energy releases Rotom, then fades
    return p


def outro_state(t: int) -> dict:
    """Energy pulls Rotom back in, the ball closes, then shrinks away."""
    p = dict(ball_scale=1.0, ball_open=1.0, ball_alpha=1.0,
             sprite_scale=0.0, sprite_alpha=0.0, flash=0.0,
             energy=0.0, phase=t * 18)
    if t < 8:
        p["ball_alpha"] = min(1.0, (t + 1) / 3)
        k = t / 7
        p["sprite_scale"] = 1.0 - 0.9 * k
        p["sprite_alpha"] = 1.0 - k
        p["energy"] = min(0.35, 0.35 * (t + 1) / 6)     # subtle: energy rises as Rotom shrinks
    elif t < 12:
        p["ball_open"] = 1 - (t - 7) / 4
        p["flash"] = (12 - t) / 4
        p["energy"] = 0.35 - 0.15 * (t - 8) / 4         # peaks low, then eases
    else:
        k = min(1.0, (t - 11) / 8)
        p["ball_open"] = 0.0
        p["ball_scale"] = 1 - k
        p["energy"] = max(0.0, 0.15 * (1 - k))          # the last of the energy fades
    return p


def progress_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("segoeuib.ttf", "seguisb.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, 11)
        except OSError:
            continue
    return ImageFont.load_default()


def render_progress(pct: float, text: str, done: bool, font) -> Image.Image:
    """A rounded bar with its text (white with a dark outline, readable on any fill)."""
    scale = 3   # drawn large and scaled down for smooth edges
    w, h = PROGRESS_W * scale, PROGRESS_H * scale
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = h // 2
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=scale * 2)
    inner = scale * 3
    fill_w = int((w - 2 * inner) * max(0.0, min(1.0, pct / 100)))
    if fill_w > 0:
        d.rounded_rectangle((inner, inner, inner + max(fill_w, h - 2 * inner), h - 1 - inner),
                            radius=r - inner, fill=PROGRESS_DONE if done else PROGRESS_FILL)
    img = img.resize((PROGRESS_W, PROGRESS_H), Image.LANCZOS)
    d = ImageDraw.Draw(img)
    while text and d.textlength(text, font=font) > PROGRESS_W - 14:
        text = text[:-2] + "…"
    d.text((PROGRESS_W / 2, PROGRESS_H / 2), text, font=font, fill="#ffffff", anchor="mm",
           stroke_width=2, stroke_fill="#0a0c14")
    return img


def read_progress(session_id: str | None):
    """(pct, text, done) for the followed session's task, else the newest background job, else None."""
    if session_id:
        plan = load_json(PROGRESS_DIR / f"plan-{session_id}.json", None)
        if isinstance(plan, dict) and isinstance(plan.get("pct"), (int, float)):
            done = bool(plan.get("done"))
            text = f"Terminado · {plan.get('total', '')} pasos" if done else f"{plan.get('paso', '?')}/{plan.get('total', '?')} · {round(plan['pct'])}%"
            return float(plan["pct"]), text, done
    best = None
    now = time.time()
    try:
        files = [f for f in PROGRESS_DIR.glob("*.json") if not f.name.startswith("plan-")]
    except OSError:
        files = []
    for f in files:
        job = load_json(f, None)
        if not isinstance(job, dict):
            continue
        at = job.get("at", 0) or 0
        at = at / 1000 if at > 1e12 else at
        done = bool(job.get("done"))
        if now - at > (PROGRESS_JOB_DONE_SECONDS if done else PROGRESS_JOB_STALE_SECONDS):
            continue
        # a running job wins over a finished one; among equals, the most recent
        if best is None or (not done, at) > (not best[3], best[0]):
            pct = float(job.get("pct", 0) or 0)
            label = str(job.get("label", f.stem))
            best = (at, pct, label + " · terminado" if done else f"{label} · {round(pct)}%", done)
    return None if best is None else best[1:]


def with_alpha(img: Image.Image, alpha: float) -> Image.Image:
    """The image with its opacity multiplied by alpha."""
    if alpha >= 1.0:
        return img
    faded = img.copy()
    faded.putalpha(faded.getchannel("A").point(lambda v: int(v * alpha)))
    return faded


def tk_photo(img: Image.Image) -> tk.PhotoImage:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = base64.b64encode(buf.getvalue()).decode("ascii")
    return tk.PhotoImage(data=data, format="png")


# ----- drawing surfaces -----
# The pet draws through a small canvas-like surface that takes PIL images:
#   LayeredSurface: a Windows layered window with per-pixel alpha, so soft edges blend
#                   into the desktop (no outline from a colour key);
#   KeyedSurface:   the Tk canvas with a colour key (#010101), used when the layered
#                   window is not available or ROTOM_LAYERED=0.

class KeyedSurface:
    def __init__(self, root: tk.Tk, w: int, h: int):
        root.attributes("-transparentcolor", KEY)   # transparent areas show through
        root.configure(bg=KEY)
        self.canvas = tk.Canvas(root, width=w, height=h, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.cache: dict[int, tuple[Image.Image, tk.PhotoImage]] = {}   # prepared clip frames
        self.live: dict[int, tk.PhotoImage] = {}    # keeps the Tk image of each item alive

    def forget(self) -> None:
        """Drop the prepared frames of the previous pet."""
        self.cache.clear()

    def prepare(self, frames: list[Image.Image]) -> None:
        """Convert clip frames to Tk images once, when a pet is loaded."""
        for f in frames:
            self.cache.setdefault(id(f), (f, tk_photo(f)))

    def _photo(self, img: Image.Image) -> tk.PhotoImage:
        hit = self.cache.get(id(img))
        return hit[1] if hit and hit[0] is img else tk_photo(img)

    def create_image(self, x, y, image=None, state="normal") -> int:
        item = self.canvas.create_image(x, y, anchor="nw", state=state)
        if image is not None:
            self.itemconfigure(item, image=image)
        return item

    def create_text(self, x, y, text="", font=None, fill="#000000", state="normal") -> int:
        return self.canvas.create_text(x, y, text=text, anchor="center", font=font, fill=fill, state=state)

    def itemconfigure(self, item: int, **kw) -> None:
        if kw.get("image") is not None:
            self.live[item] = kw["image"] = self._photo(kw["image"])
        self.canvas.itemconfigure(item, **kw)

    def coords(self, item: int, x, y) -> None:
        self.canvas.coords(item, x, y)


class LayeredSurface:
    """Composes the items with PIL and shows them with UpdateLayeredWindow."""

    def __init__(self, root: tk.Tk, w: int, h: int):
        import ctypes.wintypes as wt
        self.root, self.w, self.h = root, w, h
        self.items: dict[int, dict] = {}
        self._next = 1
        self._dirty = False
        self.fonts: dict = {}
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        vp = ctypes.c_void_p
        u32.GetParent.restype = vp
        u32.GetParent.argtypes = [vp]
        u32.GetDC.restype = vp
        u32.GetDC.argtypes = [vp]
        g32.CreateCompatibleDC.restype = vp
        g32.CreateCompatibleDC.argtypes = [vp]
        g32.CreateDIBSection.restype = vp
        g32.CreateDIBSection.argtypes = [vp, vp, wt.UINT, ctypes.POINTER(vp), vp, wt.DWORD]
        g32.SelectObject.restype = vp
        g32.SelectObject.argtypes = [vp, vp]
        u32.UpdateLayeredWindow.argtypes = [vp, vp, vp, vp, vp, vp, wt.DWORD, vp, wt.DWORD]
        get_ex = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        set_ex = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        get_ex.restype = ctypes.c_ssize_t
        get_ex.argtypes = [vp, ctypes.c_int]
        set_ex.restype = ctypes.c_ssize_t
        set_ex.argtypes = [vp, ctypes.c_int, ctypes.c_ssize_t]

        root.update_idletasks()
        self.hwnd = u32.GetParent(root.winfo_id()) or root.winfo_id()
        GWL_EXSTYLE, WS_EX_LAYERED = -20, 0x00080000
        set_ex(self.hwnd, GWL_EXSTYLE, get_ex(self.hwnd, GWL_EXSTYLE) | WS_EX_LAYERED)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                        ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        self.screen_dc = u32.GetDC(None)
        self.mem_dc = g32.CreateCompatibleDC(self.screen_dc)
        self.bits = vp()
        self.bitmap = g32.CreateDIBSection(self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(self.bits), None, 0)
        if not self.bitmap or not self.bits:
            raise OSError("CreateDIBSection failed")
        g32.SelectObject(self.mem_dc, self.bitmap)
        self.size = wt.SIZE(w, h)
        self.origin = wt.POINT(0, 0)
        self.blend = BLENDFUNCTION(0, 0, 255, 1)        # AC_SRC_OVER, per-pixel alpha
        self.u32, self.g32 = u32, g32
        self._push(Image.new("RGBA", (w, h), (0, 0, 0, 0)))   # fails here if not supported

    def forget(self) -> None:
        pass

    def prepare(self, frames) -> None:
        pass                                            # PIL images are used as they are

    def _new(self, **item) -> int:
        n = self._next
        self._next += 1
        self.items[n] = item
        self._invalidate()
        return n

    def create_image(self, x, y, image=None, state="normal") -> int:
        return self._new(kind="image", x=x, y=y, image=image, state=state)

    def create_text(self, x, y, text="", font=None, fill="#000000", state="normal") -> int:
        return self._new(kind="text", x=x, y=y, text=text, font=font, fill=fill, state=state)

    def itemconfigure(self, item: int, **kw) -> None:
        self.items[item].update(kw)
        self._invalidate()

    def coords(self, item: int, x, y) -> None:
        it = self.items[item]
        if (it["x"], it["y"]) != (x, y):
            it["x"], it["y"] = x, y
            self._invalidate()

    def _invalidate(self) -> None:
        if not self._dirty:
            self._dirty = True
            self.root.after_idle(self._redraw)

    def _font(self, spec):
        if spec not in self.fonts:
            family, size, *style = spec
            bold = "bold" in style
            names = (["segoeuib.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"])
            font = None
            for name in names:
                try:
                    font = ImageFont.truetype(name, round(size * 96 / 72))   # points -> px at 96 dpi
                    break
                except OSError:
                    pass
            self.fonts[spec] = font or ImageFont.load_default()
        return self.fonts[spec]

    def _redraw(self) -> None:
        self._dirty = False
        frame = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        for it in self.items.values():
            if it["state"] == "hidden":
                continue
            if it["kind"] == "image" and it["image"] is not None:
                src = it["image"] if it["image"].mode == "RGBA" else it["image"].convert("RGBA")
                x, y = round(it["x"]), round(it["y"])
                l, t = max(0, -x), max(0, -y)
                r, b = min(src.width, self.w - x), min(src.height, self.h - y)
                if r > l and b > t:
                    part = src if (l, t, r, b) == (0, 0, src.width, src.height) else src.crop((l, t, r, b))
                    frame.alpha_composite(part, (x + l, y + t))
            elif it["kind"] == "text" and it["text"]:
                ImageDraw.Draw(frame).text((it["x"], it["y"]), it["text"], font=self._font(it["font"]),
                                           fill=it["fill"], anchor="mm")
        try:
            self._push(frame)
        except Exception:
            log_error(traceback.format_exc())

    def _push(self, frame: Image.Image) -> None:
        r, g, b, a = frame.convert("RGBa").split()        # Windows wants premultiplied BGRA
        data = Image.merge("RGBA", (b, g, r, a)).tobytes()
        self.g32.GdiFlush()
        ctypes.memmove(self.bits, data, len(data))
        ok = self.u32.UpdateLayeredWindow(self.hwnd, self.screen_dc, None, ctypes.byref(self.size),
                                          self.mem_dc, ctypes.byref(self.origin), 0,
                                          ctypes.byref(self.blend), 2)    # ULW_ALPHA
        if not ok:
            raise OSError(f"UpdateLayeredWindow failed ({ctypes.GetLastError()})")


def make_surface(root: tk.Tk, w: int, h: int):
    if sys.platform == "win32" and os.environ.get("ROTOM_LAYERED", "1") != "0":
        try:
            return LayeredSurface(root, w, h)
        except Exception:
            log_error("layered window not available, using the colour key:\n" + traceback.format_exc())
    return KeyedSurface(root, w, h)


def yellow_of(img: Image.Image) -> Image.Image:
    """A frame recoloured as a yellow ramp (alpha kept).

    Each pixel's brightness is mapped onto a dark-gold to pale-yellow ramp, so
    the whole body turns yellow while the outlines and shading stay readable.
    """
    lum = img.convert("L")
    tinted = ImageOps.colorize(lum, black=YELLOW_SHADOW, mid=YELLOW_MID,
                               white=YELLOW_LIGHT).convert("RGBA")
    tinted.putalpha(img.getchannel("A"))
    return tinted


def blend_yellow(frames: list[Image.Image], a: str, b: str, yellow=YELLOW_STATES) -> list[Image.Image]:
    """Transition frames with the yellow tint ramped in or out.

    A transition that leaves a yellow state starts fully yellow and fades to the
    normal colours; one that enters a yellow state does the reverse.
    """
    leaving = a in yellow
    n = len(frames)
    out = []
    for i, f in enumerate(frames):
        w = (1 - i / (n - 1)) if leaving else (i / (n - 1))
        out.append(Image.blend(f, yellow_of(f), w))
    return out


class Rotom:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Rotom")
        self.root.overrideredirect(True)                 # no title bar
        self.root.attributes("-topmost", True)           # stays above other apps

        pet = build_pet(initial_pet())
        self.shown = "idle"       # state whose loop is on screen
        self.state = "idle"
        self.trans = None         # (transition clip, target state) while one plays
        self.trans_index = 0
        self.pending_pet = None   # {"id", "data"} while a pet change is loading
        self.w = pet["clips"]["idle"][0][0].width
        self.h = pet["clips"]["idle"][0][0].height
        total_h = BUBBLE_H + self.h

        pos = load_json(POS, None)
        if pos:
            x, y = pos["x"], pos["y"]
        else:
            x = self.root.winfo_screenwidth() - self.w - 40
            y = self.root.winfo_screenheight() - total_h - 90
        self.root.geometry(f"{self.w}x{total_h}+{x}+{y}")

        self.canvas = make_surface(self.root, self.w, total_h)
        self._apply_pet(pet)
        # start with a transparent frame so Rotom never shows before the Poke Ball intro
        self.blank_photo = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        self.image_item = self.canvas.create_image(0, BUBBLE_H, image=self.blank_photo)
        self.bubble_item = self.canvas.create_image(0, 0, state="hidden")
        self.count_item = self.canvas.create_text(
            self.screen_x, BUBBLE_H, text="?",
            font=("Segoe UI", 16, "bold"), fill="#14213d", state="hidden")
        self.progress_item = self.canvas.create_image(
            (self.w - PROGRESS_W) // 2, BUBBLE_H + PROGRESS_Y, state="hidden")
        self.progress_font = progress_font()
        self.progress_key = None      # (pct, text, done) last drawn, or None when hidden
        self.progress_photo = None
        self.progress_read_at = 0.0
        self.task_count = None   # refreshed by a background thread
        self._count_text = None
        self.quit_requested = False  # set by the thread when Claude has closed
        threading.Thread(target=self._task_loop, daemon=True).start()
        self.font = bubble_font()
        self.bubble_base = None      # rendered bubble for the current message
        self.bubble_photo = None     # keeps the Tk image alive
        self.bubble_alpha = None     # alpha last drawn

        self.root.bind("<ButtonPress-1>", self.on_press)
        self.root.bind("<B1-Motion>", self.on_drag)
        self.root.bind("<ButtonRelease-1>", self.on_release)
        self.root.bind("<Button-3>", self.show_menu)     # right-click: pick a pet, or close
        self.root.bind("<Escape>", lambda e: self.request_close())

        self.mode = "normal"       # "intro" | "normal" | "outro" | "swap"
        self.anim_t = 0
        self._anim_running = False
        self.anim_photo = None

        self.since = time.time()
        self.frame_index = 0
        self.last_key = None      # (session, ts) of the followed session's event already handled
        self.latest_key = None    # (session, ts) of the most recently active session
        self.followed_sid = None  # session currently shown
        self.pinned_sid = None    # session picked by a click on Rotom (None = auto)
        self.dialog_key = None    # (session, text) last shown in the bubble
        self.dialog_visible = False
        self.bubble_since = time.time()  # when the bubble last received an update
        self.primed = False       # first read records the current event without reacting
        self._state_mtime = None  # last seen modification time of state.json
        self._drag_dx = self._drag_dy = 0
        self._moved = False

        self.root.after(POLL_MS, self.poll)
        self.root.after(self.frame_ms, self.animate)
        self.root.after(FADE_TICK_MS, self.fade_tick)
        self.start_anim("intro")          # Rotom comes out of a Poke Ball on start

    # ----- window dragging and clicks -----
    def on_press(self, event):
        self._drag_dx = event.x_root - self.root.winfo_x()
        self._drag_dy = event.y_root - self.root.winfo_y()
        self._moved = False

    def on_drag(self, event):
        self._moved = True
        self.root.geometry(f"+{event.x_root - self._drag_dx}+{event.y_root - self._drag_dy}")

    def on_release(self, event):
        if self._moved:
            save_json(POS, {"x": self.root.winfo_x(), "y": self.root.winfo_y()})
        elif event.y < BUBBLE_H:
            self.hide_bubble()           # click the bubble to dismiss it
        else:
            self.cycle_session()         # click Rotom: next session, its colour and last message

    def quit(self):
        self.root.destroy()

    # ----- pet choice -----
    def _apply_pet(self, pet: dict) -> None:
        """Use a pet built by build_pet (Tk thread)."""
        self.pet_id = pet["id"]
        self.frame_ms = pet["frame_ms"]
        self.yellow_states = pet["yellow_states"]
        self.screen_x, self.screen_y = pet["screen_x"], pet["screen_y"]
        self.show_count = pet["show_count"]
        # a clip is (frames, head top row per frame)
        self.clips, self.clips_yellow = pet["clips"], pet["clips_yellow"]
        self.trans_clips, self.trans_yellow = pet["trans_clips"], pet["trans_yellow"]
        self.pil_idle = pet["pil_idle"]
        self.canvas.forget()
        for clip in [*self.clips.values(), *self.clips_yellow.values(),
                     *self.trans_clips.values(), *self.trans_yellow.values()]:
            self.canvas.prepare(clip[0])
        self.trans = None
        self.shown = self.state if self.state in self.clips else "idle"
        self.frame_index = 0

    def show_menu(self, event) -> None:
        """Right-click menu: the pets to choose from, then Close."""
        menu = tk.Menu(self.root, tearoff=0)
        self._menu_choice = tk.StringVar(value=self.pet_id)     # kept alive while the menu is open
        busy = self.mode != "normal" or self.pending_pet is not None
        for pid, (label, _) in pet_choices().items():
            menu.add_radiobutton(label=label, value=pid, variable=self._menu_choice,
                                 state="disabled" if busy else "normal",
                                 command=lambda p=pid: self.switch_pet(p))
        menu.add_separator()
        menu.add_command(label="Cerrar", command=self.request_close)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def switch_pet(self, pet_id: str) -> None:
        """Change pet: the current one goes into the Poke Ball, the new one comes out."""
        if pet_id == self.pet_id or self.mode != "normal" or self.pending_pet is not None:
            return
        save_json(CHOICE, {"pet": pet_id})
        job = {"id": pet_id, "data": None}
        self.pending_pet = job

        def load():
            try:
                job["data"] = build_pet(pet_id, (self.w, self.h))
            except BaseException:
                log_error(traceback.format_exc())
                job["data"] = build_pet(BUILTIN, (self.w, self.h))

        threading.Thread(target=load, daemon=True).start()
        self.start_anim("swap")

    # ----- Poke Ball intro and outro -----
    def start_anim(self, mode: str) -> None:
        self.mode = mode
        self.anim_t = 0
        if not self._anim_running:
            self._anim_running = True
            self.root.after(ANIM_MS, self.anim_step)

    def request_close(self) -> None:
        """Close with the Poke Ball outro (right-click, Esc, or Claude closed)."""
        if self.mode != "outro":
            self.start_anim("outro")

    def _set_overlays(self, visible: bool) -> None:
        """Hide the bubble and number while the ball is on screen."""
        if visible:
            if self.show_count:
                self.canvas.itemconfigure(self.count_item, state="normal")
            if self.progress_key is not None:
                self.canvas.itemconfigure(self.progress_item, state="normal")
            if self.dialog_visible:
                self.canvas.itemconfigure(self.bubble_item, state="normal")
        else:
            self.canvas.itemconfigure(self.count_item, state="hidden")
            self.canvas.itemconfigure(self.bubble_item, state="hidden")
            self.canvas.itemconfigure(self.progress_item, state="hidden")

    def anim_step(self) -> None:
        if self.mode == "normal":
            self._anim_running = False
            return
        t = self.anim_t
        if self.mode == "intro":
            if t >= INTRO_FRAMES:
                self.mode = "normal"
                self._anim_running = False
                # hand over to the loop of the current shown state, from its first frame
                self.frame_index = 0
                self._show(self._loop_clip(self.shown), 0)
                self._set_overlays(True)
                return
            frame = pokeball_frame(self.pil_idle[t % len(self.pil_idle)], **intro_state(t))
        else:  # outro, or swap (an outro followed by the new pet's intro)
            if t >= OUTRO_FRAMES:
                if self.mode == "outro":
                    self.root.destroy()
                    return
                job = self.pending_pet
                if job["data"] is None:              # still loading: wait with an empty window
                    self.root.after(ANIM_MS, self.anim_step)
                    return
                self._apply_pet(job["data"])
                self.pending_pet = None
                self.mode = "intro"
                self.anim_t = 0
                self.root.after(ANIM_MS, self.anim_step)
                return
            frame = pokeball_frame(self.pil_idle[t % len(self.pil_idle)], **outro_state(t))

        self.anim_photo = frame
        self.canvas.itemconfigure(self.image_item, image=self.anim_photo)
        self._set_overlays(False)
        self.anim_t += 1
        self.root.after(ANIM_MS, self.anim_step)

    # ----- bubble -----
    def show_bubble(self, text: str) -> None:
        self.bubble_base = render_bubble(text, self.w, self.font)
        self.dialog_visible = True
        self.bubble_alpha = None
        self.set_bubble_alpha(1.0)
        # during the Poke Ball intro or outro the bubble stays hidden; _set_overlays shows it later
        if self.mode == "normal":
            self.canvas.itemconfigure(self.bubble_item, state="normal")

    def hide_bubble(self) -> None:
        self.dialog_visible = False
        self.bubble_alpha = None
        self.canvas.itemconfigure(self.bubble_item, state="hidden")

    def set_bubble_alpha(self, alpha: float) -> None:
        alpha = round(max(0.0, min(1.0, alpha)) * 20) / 20   # steps of 5%
        if alpha == self.bubble_alpha or self.bubble_base is None:
            return
        self.bubble_alpha = alpha
        self.bubble_photo = with_alpha(self.bubble_base, alpha)
        self.canvas.itemconfigure(self.bubble_item, image=self.bubble_photo)

    def fade_tick(self):
        """Fade the bubble during its last seconds, then hide it."""
        if self.dialog_visible:
            elapsed = time.time() - self.bubble_since
            fade_start = BUBBLE_SECONDS - BUBBLE_FADE_SECONDS
            if elapsed >= BUBBLE_SECONDS:
                self.hide_bubble()
            elif elapsed > fade_start:
                self.set_bubble_alpha(1 - (elapsed - fade_start) / BUBBLE_FADE_SECONDS)
            else:
                self.set_bubble_alpha(1.0)
        # check often only while the bubble is on screen
        self.root.after(FADE_TICK_MS if self.dialog_visible else FADE_IDLE_TICK_MS,
                        self.fade_tick)

    # ----- state handling -----
    def set_state(self, state: str) -> None:
        if state not in self.clips:
            state = "idle"
        if state != self.state:
            self.state = state          # the loop changes at the end of the current one
            self.since = time.time()

    def sync(self) -> None:
        # "done" has no timer: it stays (yellow) until the session sends a new event,
        # i.e. the user submits a prompt there (UserPromptSubmit -> working)
        self.read_state()

    @staticmethod
    def _session_order(sessions: dict) -> list:
        """Session ids, most recently active first."""
        return sorted(sessions, key=lambda k: sessions[k].get("ts", 0), reverse=True)

    def cycle_session(self) -> None:
        """Click on Rotom: show the next session (state colour and last message)."""
        data = load_json(STATE, None)
        sessions = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(sessions, dict) or len(sessions) < 2:
            if self.state == "ask":
                self.set_state("idle")   # nothing to switch to: acknowledge the alert
            return
        order = self._session_order(sessions)
        current = order.index(self.followed_sid) if self.followed_sid in order else -1
        self.pinned_sid = order[(current + 1) % len(order)]
        self._state_mtime = None         # force a re-read with the new choice
        self.read_state()

    def read_state(self) -> None:
        """Update the pet and bubble from the followed session, only when state.json changed.

        The followed session is the most recently active one, unless the user
        clicked Rotom to pick another. Any new event in any session returns to
        the most recent one.
        """
        try:
            mtime = STATE.stat().st_mtime
        except OSError:
            return
        if mtime == self._state_mtime:
            return
        self._state_mtime = mtime

        data = load_json(STATE, None)
        sessions = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(sessions, dict) or not sessions:
            return
        latest = self._session_order(sessions)[0]
        latest_key = (latest, sessions[latest].get("ts"))
        if latest_key != self.latest_key:
            self.latest_key = latest_key
            self.pinned_sid = None       # new activity: back to auto-follow

        sid = self.pinned_sid if self.pinned_sid in sessions else latest
        info = sessions[sid]

        now = time.time()
        key = (sid, info.get("ts"))
        if key != self.last_key:
            self.last_key = key
            self.followed_sid = sid
            self.bubble_since = now          # any new update restarts the bubble timer
            if self.primed:
                self.set_state(info.get("state", "idle"))
            elif info.get("state") == "done":
                # on start, a session that already finished keeps Rotom yellow;
                # other states are not replayed (a stale "ask" would show a question)
                self.set_state("done")
        self.primed = True

        text = info.get("message", "") or ""
        dialog_key = (sid, text)
        if dialog_key != self.dialog_key:
            self.dialog_key = dialog_key
            if text:
                self.show_bubble(text)
            else:
                self.hide_bubble()

    def poll(self):
        if self.quit_requested:
            self.request_close()  # Claude has closed: the pet closes too
            return
        if CLOSE_REQUEST.exists():    # a file-based close, used for testing from outside
            try:
                CLOSE_REQUEST.unlink()
            except OSError:
                pass
            self.request_close()
            return
        self.sync()
        self.update_progress()
        self.root.after(POLL_MS, self.poll)

    def update_progress(self) -> None:
        """Progress bar under Rotom: the followed session's task steps, or a background job."""
        now = time.time()
        if now - self.progress_read_at < PROGRESS_POLL_SECONDS:
            return
        self.progress_read_at = now
        sid = self.followed_sid or (self.latest_key[0] if self.latest_key else None)
        info = read_progress(sid)
        key = None if info is None else (round(info[0], 1), info[1], info[2])
        if key == self.progress_key:
            return
        self.progress_key = key
        if key is None:
            self.canvas.itemconfigure(self.progress_item, state="hidden")
            return
        self.progress_photo = render_progress(*key, font=self.progress_font)
        self.canvas.itemconfigure(self.progress_item, image=self.progress_photo,
                                  state="normal" if self.mode == "normal" else "hidden")

    # ----- animation -----
    def _task_loop(self) -> None:
        """Background thread: refreshes the task count and watches for Claude closing.

        Once Claude has been seen running, the pet asks to quit after
        CLAUDE_GONE_CHECKS checks in a row with no claude.exe process.
        """
        seen_claude = False
        absent = 0
        while True:
            try:
                rows = process_table()
                if rows:
                    self.task_count = count_background_tasks(rows)
                    if claude_running(rows):
                        seen_claude = True
                        absent = 0
                    elif seen_claude:
                        absent += 1
                        if absent >= CLAUDE_GONE_CHECKS:
                            self.quit_requested = True   # the Tk thread closes the window
                            return
                else:
                    self.task_count = None
            except Exception:
                log_error(traceback.format_exc())
                self.task_count = None
            time.sleep(TASK_POLL_SECONDS)

    def _make_clip(self, frames: list[Image.Image]):
        return (frames, tops_of(frames))

    def _yellow_allowed(self) -> bool:
        """Rotom is yellow only when no background tasks are running (count 0 or unknown)."""
        return not (self.task_count is not None and self.task_count > 0)

    def _loop_clip(self, state: str):
        if state in self.clips_yellow and self._yellow_allowed():
            return self.clips_yellow[state]
        return self.clips[state]

    def _trans_clip(self, a: str, b: str):
        if (a, b) in self.trans_yellow and self._yellow_allowed():
            return self.trans_yellow[(a, b)]
        return self.trans_clips.get((a, b))

    def _show(self, clip, index: int) -> None:
        images, tops = clip
        self.canvas.itemconfigure(self.image_item, image=images[index])
        # move the bubble and the number with Rotom's head in this frame
        head_top = tops[index]
        self.canvas.coords(self.bubble_item, 0, head_top - 3)   # tail tip 3 px above the head
        self.canvas.coords(self.count_item, self.screen_x, BUBBLE_H + head_top + self.screen_y)
        count_text = "?" if self.task_count is None else str(self.task_count)
        if count_text != self._count_text:      # redraw only when the number changes
            self._count_text = count_text
            self.canvas.itemconfigure(self.count_item, text=count_text)

    def _step(self) -> None:
        """Advance one frame: the current loop, or a transition in progress.

        A state change waits for the current loop to reach its last frame, then
        plays the transition clip for that pair (if there is one) and the new loop.
        """
        if self.trans is not None:
            clip, target = self.trans
            self.trans_index += 1
            if self.trans_index < len(clip[0]):
                self._show(clip, self.trans_index)
                return
            self.trans = None
            self.shown = target
            self.frame_index = 0
            self._show(self._loop_clip(self.shown), 0)
            return

        clip = self._loop_clip(self.shown)
        last = len(clip[0]) - 1
        if self.shown != self.state and self.frame_index == last:
            tclip = self._trans_clip(self.shown, self.state)
            if tclip is not None:
                self.trans = (tclip, self.state)
                self.trans_index = 0
                self._show(tclip, 0)
            else:                                   # no transition clip: switch directly
                self.shown = self.state
                self.frame_index = 0
                self._show(self._loop_clip(self.shown), 0)
            return
        self.frame_index = (self.frame_index + 1) % (last + 1)
        self._show(clip, self.frame_index)

    def animate(self):
        if self.mode == "normal":    # the ball animation draws the sprite otherwise
            self._step()
        self.root.after(self.frame_ms, self.animate)

    def run(self):
        self.root.mainloop()


def log_error(text: str) -> None:
    """Record errors, since pythonw has no console to show them."""
    try:
        ROOT.mkdir(parents=True, exist_ok=True)
        with open(ROOT / "pet.log", "a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


if __name__ == "__main__":
    try:
        stop_other_pets()            # safety check: close any other copy first
    except Exception:
        log_error(traceback.format_exc())
    lock = None
    for _ in range(20):         # wait for the old port to be released
        lock = acquire_lock()
        if lock is not None:
            break
        time.sleep(0.25)
    if lock is None:
        sys.exit(0)
    threading.Thread(target=serve_lock, args=(lock,), daemon=True).start()
    try:
        Rotom().run()
    except Exception:
        log_error(traceback.format_exc())
        raise
