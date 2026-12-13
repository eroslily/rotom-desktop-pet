"""Rotom animations, prototype 2.0.

Builds smoother versions of the four Rotom states from the original WebM clips:

  1. Loops: each clip is repeated three times, motion-interpolated with ffmpeg
     (minterpolate, motion-compensated) from 12 fps to 36 fps, and the middle
     copy is kept, so the last frame joins the first without a jump. Each frame
     then goes through the same background cleanup as the v1 converter.
  2. Transitions: for every ordered pair of states, a motion-compensated bridge from
     the end of loop A to the start of loop B (ffmpeg minterpolate on colour and
     alpha, eased timing). Limbs travel to their new places instead of ghosting.
     Playing loop A, then transition A->B, then loop B gives a smooth change.

Output goes to ./out/ only. The live pet and its sprites in Pictures\\Rotom are not touched.
"""
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # reuse the v1 cleanup and palette code
import webm_to_gif as v1  # noqa: E402

SRC = v1.SRC
OUT = HERE / "out"
TRANS = OUT / "transitions"
WORK = HERE / "work"
TARGET_FPS = 36
DURATION_MS = round(1000 / TARGET_FPS)
TRANSITION_FRAMES = 16
STATES = ["idle", "working", "happy", "asking"]  # webm names; pet names: idle, working, done, ask


def smoothstep(t: float) -> float:
    return t * t * (3 - 2 * t)


def interpolated_loop(state: str) -> list[Image.Image]:
    """Motion-interpolated RGBA frames of one loop, cleaned like v1."""
    tmp = Path(tempfile.mkdtemp(prefix=f"loop_{state}_", dir=WORK))
    try:
        src_dir = tmp / "src"
        frames = v1.extract_frames(SRC / f"rotom_{state}.webm", src_dir)
        n = len(frames)
        # three copies, so the middle copy has real neighbours on both sides
        looped = tmp / "looped"
        looped.mkdir()
        for copy in range(3):
            for i, f in enumerate(frames):
                shutil.copy(f, looped / f"f{copy * n + i:04d}.png")
        interp = tmp / "interp"
        interp.mkdir()
        subprocess.run([str(v1.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                        "-framerate", "12", "-i", str(looped / "f%04d.png"),
                        "-vf", f"minterpolate=fps={TARGET_FPS}:mi_mode=mci:"
                               "mc_mode=aobmc:me_mode=bidir:vsbmc=1",
                        str(interp / "g%05d.png")], check=True)
        all_frames = sorted(interp.glob("g*.png"))
        # one loop = n source frames, each becoming RATIO frames at the new rate.
        # minterpolate may drop a few frames at the ends, so the window starts at
        # the exact period instead of at len // 3.
        ratio = TARGET_FPS // 12
        period = n * ratio
        assert len(all_frames) >= 2 * period, "interpolation returned too few frames"
        middle = all_frames[period:2 * period]
        return [v1.clean_frame(Image.open(p)) for p in middle]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def premultiplied(rgba: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(rgba, dtype=np.float32) / 255.0
    a = arr[..., 3:4]
    return arr[..., :3] * a, a


def unpremultiply(pm: np.ndarray, a: np.ndarray) -> Image.Image:
    rgb = np.where(a > 1e-6, pm / np.maximum(a, 1e-6), 0.0)
    out = np.concatenate([np.clip(rgb, 0, 1), a], axis=-1)
    return Image.fromarray((out * 255 + 0.5).astype(np.uint8), "RGBA")


def _bayer8() -> np.ndarray:
    """8x8 Bayer threshold matrix scaled to (0, 1)."""
    m = np.array([[0, 2], [3, 1]], dtype=float)
    for _ in range(2):
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / 64


BAYER8 = _bayer8()


def _alpha_curve(v: int) -> int:
    """Clean the interpolated alpha: 0 below ALPHA_LO, 255 above ALPHA_HI, smooth ramp between."""
    t = min(1.0, max(0.0, (v - ALPHA_LO) / (ALPHA_HI - ALPHA_LO)))
    return round(255 * t * t * (3 - 2 * t))


ALPHA_MIX = 0.0  # share of the motion-compensated mask in the silhouette (rest: eased fade)
ALPHA_LO = 40   # alpha below this is fully transparent (removes faint background noise)
ALPHA_HI = 215  # alpha above this is fully opaque; in between the edge fades smoothly
ALPHA_CURVE = [_alpha_curve(v) for v in range(256)]


def body_colour(frames: list[Image.Image]) -> tuple[int, int, int]:
    """Median colour of the opaque pixels across the frames."""
    px = np.concatenate([np.asarray(f.convert("RGBA"))[np.asarray(f.getchannel("A")) > 200][:, :3]
                         for f in frames])
    return tuple(int(v) for v in np.median(px, axis=0))


def motion_transition(a_frames: list[Image.Image], b_frames: list[Image.Image],
                      steps: int) -> list[Image.Image]:
    """Motion-compensated bridge from the end of loop A to the start of loop B.

    The colour and the alpha mask are interpolated separately with ffmpeg's
    motion-compensated minterpolate, so body parts travel to their new places
    instead of ghosting. The gap between the last A frame and the first B frame
    is sampled at SUB sub-steps and read at eased times (smoothstep).
    """
    sub = 32
    pad = 2  # extra frames at each end: ffmpeg trims a few frames at the ends
    src = [a_frames[-4], a_frames[-3], a_frames[-2], a_frames[-1],
           b_frames[0], b_frames[1], b_frames[2], b_frames[3]]
    src = [src[0]] * pad + src + [src[-1]] * pad
    gap_start = (pad + 3) * sub        # index of A's last frame in the output
    fill = body_colour(src)
    a_alpha = np.asarray(src[pad + 3].getchannel("A"), dtype=float) / 255.0
    b_alpha = np.asarray(src[pad + 4].getchannel("A"), dtype=float) / 255.0
    tmp = Path(tempfile.mkdtemp(prefix="bridge_", dir=WORK))
    try:
        planes = {}
        for kind in ("rgb", "alpha"):
            inp = tmp / f"in_{kind}"
            outp = tmp / f"out_{kind}"
            inp.mkdir()
            outp.mkdir()
            for i, f in enumerate(src):
                if kind == "rgb":
                    # fill the transparent area with the body colour, not black, so
                    # limbs do not darken while they move across the background
                    img = Image.new("RGB", f.size, fill)
                    img.paste(f, (0, 0), f)
                else:
                    img = f.getchannel("A").convert("RGB")
                img.save(inp / f"f{i:02d}.png")
            subprocess.run([str(v1.FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                            "-framerate", "12", "-i", str(inp / "f%02d.png"),
                            "-vf", f"minterpolate=fps={12 * sub}:mi_mode=mci:"
                                   "mc_mode=aobmc:me_mode=bidir:vsbmc=1",
                            str(outp / "g%05d.png")], check=True)
            planes[kind] = sorted(outp.glob("g*.png"))
        frames = []
        for i in range(1, steps + 1):
            t = smoothstep(i / (steps + 1))
            idx = gap_start + round(t * sub)
            rgb = Image.open(planes["rgb"][idx]).convert("RGB")
            mc = np.asarray(Image.open(planes["alpha"][idx]).convert("L"), dtype=float) / 255.0
            # silhouette: motion-compensated mask blended with an eased fade, so one
            # badly estimated mask cannot pop a large area in a single frame
            lin = (1 - t) * a_alpha + t * b_alpha
            mixed = ALPHA_MIX * mc + (1 - ALPHA_MIX) * lin
            # GIF transparency is all-or-nothing, so a fade is dissolved with an ordered
            # (Bayer) dither: each pixel switches on at its own point in the fade.
            tiles = np.tile(BAYER8, (mixed.shape[0] // 8 + 1, mixed.shape[1] // 8 + 1))
            tiles = tiles[:mixed.shape[0], :mixed.shape[1]]
            alpha = Image.fromarray(np.where(mixed > tiles, 255, 0).astype(np.uint8), "L")
            rgba = rgb.convert("RGBA")
            rgba.putalpha(alpha)
            frames.append(rgba)
        return frames
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def save_gif(path: Path, rgba_frames: list[Image.Image]) -> None:
    gif_frames = [v1.to_gif_frame(f) for f in rgba_frames]
    path.parent.mkdir(parents=True, exist_ok=True)
    gif_frames[0].save(path, save_all=True, append_images=gif_frames[1:],
                       duration=DURATION_MS, loop=0, disposal=2,
                       transparency=v1.TRANSPARENT_INDEX)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    loops = {}
    for state in STATES:
        frames = interpolated_loop(state)
        loops[state] = frames
        save_gif(OUT / f"rotom_{state}_v2.gif", frames)
        print(f"loop {state}: {len(frames)} frames at {DURATION_MS} ms")

    for a in STATES:
        for b in STATES:
            if a == b:
                continue
            frames = motion_transition(loops[a], loops[b], TRANSITION_FRAMES)
            save_gif(TRANS / f"{a}_to_{b}.gif", frames)
    print(f"transitions: {len(STATES) * (len(STATES) - 1)} files in {TRANS}")


if __name__ == "__main__":
    main()
