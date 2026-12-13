"""Convert Rotom WebM clips into clean transparent GIFs for the desktop pet.

Per frame:
  1. Flood-fill the black background from the four corners (keeps dark
     details inside the artwork).
  2. Remove dark pixels that touch the background (the dark halo), twice.
  3. Remove tiny loose islands (stray specks).
  4. Quantize without dithering and keep index 255 as the transparent colour,
     so no coloured dots appear along the edges.

Frames stay at the native 256x256 so no resampling blends black into the edges.
Old GIFs are moved to gif_backup/ first.
"""
import shutil
import subprocess
import tempfile
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

import imageio_ffmpeg

FFMPEG = Path(imageio_ffmpeg.get_ffmpeg_exe())   # the ffmpeg binary bundled with imageio-ffmpeg
SRC = Path.home() / "Pictures" / "Rotom"
BACKUP = SRC / "gif_backup"
BG_TOLERANCE = 60       # flood-fill tolerance for the black background
HALO_MAX = 110          # dark pixels (max channel) next to the background are removed
SPECK_MAX_PIXELS = 10   # opaque islands this small or smaller are removed
STATES = ["idle", "working", "happy", "asking"]
FPS = 12                # source clips are 12 fps
TRANSPARENT_INDEX = 255


def extract_frames(webm: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(webm), str(out_dir / "f%04d.png")], check=True)
    return sorted(out_dir.glob("f*.png"))


def neighbours_touch(mask: np.ndarray) -> np.ndarray:
    """True where a pixel has a 4-neighbour that is True in mask."""
    touch = np.zeros_like(mask)
    touch[1:, :] |= mask[:-1, :]
    touch[:-1, :] |= mask[1:, :]
    touch[:, 1:] |= mask[:, :-1]
    touch[:, :-1] |= mask[:, 1:]
    return touch


def remove_small_islands(opaque: np.ndarray) -> np.ndarray:
    h, w = opaque.shape
    seen = np.zeros_like(opaque)
    keep = opaque.copy()
    for y in range(h):
        for x in range(w):
            if not opaque[y, x] or seen[y, x]:
                continue
            comp = []
            queue = deque([(y, x)])
            seen[y, x] = True
            while queue:
                cy, cx = queue.popleft()
                comp.append((cy, cx))
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and opaque[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((ny, nx))
            if len(comp) <= SPECK_MAX_PIXELS:
                for cy, cx in comp:
                    keep[cy, cx] = False
    return keep


def clean_frame(img: Image.Image) -> Image.Image:
    rgba = img.convert("RGBA")
    w, h = rgba.size
    for corner in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        ImageDraw.floodfill(rgba, corner, (0, 0, 0, 0), thresh=BG_TOLERANCE)

    arr = np.array(rgba)
    opaque = arr[..., 3] > 0
    max_channel = arr[..., :3].max(axis=-1)

    for _ in range(2):  # strip the dark halo layer by layer
        touches_bg = neighbours_touch(~opaque)
        opaque = opaque & ~(touches_bg & (max_channel <= HALO_MAX))

    opaque = remove_small_islands(opaque)

    out = arr.copy()
    out[~opaque] = (0, 0, 0, 0)
    return Image.fromarray(out, "RGBA")


def to_gif_frame(rgba: Image.Image) -> Image.Image:
    alpha = np.array(rgba)[..., 3] == 0
    rgb = rgba.convert("RGB")
    p = rgb.quantize(colors=255, dither=Image.Dither.NONE)
    idx = np.array(p)
    idx[alpha] = TRANSPARENT_INDEX
    out = Image.fromarray(idx.astype(np.uint8), "P")
    out.putpalette(p.getpalette())
    return out


def main() -> None:
    BACKUP.mkdir(exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix="rotom_frames_"))
    for state in STATES:
        webm = SRC / f"rotom_{state}.webm"
        gif = SRC / f"rotom_{state}.gif"
        backup = BACKUP / gif.name
        if gif.exists() and not backup.exists():  # never overwrite an existing backup
            shutil.move(str(gif), str(backup))

        frames = extract_frames(webm, tmp_root / state)
        gif_frames = [to_gif_frame(clean_frame(Image.open(f))) for f in frames]

        duration = int(1000 / FPS)
        gif_frames[0].save(gif, save_all=True, append_images=gif_frames[1:],
                           duration=duration, loop=0, disposal=2,
                           transparency=TRANSPARENT_INDEX)
        print(f"{gif.name}: {len(gif_frames)} frames, {duration} ms each")

    shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
