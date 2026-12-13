# Rotom prototype 2.0 (animations)

Prototype only. The live pet (`rotom_pet.py`) and the sprites in
`~/Pictures/Rotom` are not changed.

## What is here

- `make_v2.py`: builds everything below from the original WebM clips in `Pictures\Rotom`.
  Run with `python make_v2.py` (about 2 minutes). It reuses the v1 cleanup in `..\webm_to_gif.py`.
- `check_v2.py`: prints the smoothness numbers below and saves `preview_happy_to_working.png`.
- `out/rotom_<state>_v2.gif`: one smooth loop per state, 30 frames at 28 ms (36 fps).
  States use the webm names: `idle`, `working`, `happy` (the pet's `done`), `asking` (the pet's `ask`).
- `out/transitions/<from>_to_<to>.gif`: 12 transitions, 16 frames at 28 ms each.
  Play: loop A, then `A_to_B` once, then loop B.
- `preview_sheet.png`, `preview_happy_to_working.png`: contact sheets for review.
- `work/`: temporary frames (safe to delete).

## How it was made

1. **Loops:** each 10-frame clip (12 fps) is repeated three times and motion-interpolated
   with ffmpeg `minterpolate` (motion-compensated) to 36 fps. The middle copy is kept, cut at
   the exact period (30 frames). Each frame then goes through the v1 background cleanup.
2. **Transitions (motion bridge):** the last 4 frames of loop A and the first 4 of loop B
   are put on a black-free timeline (the transparent area is filled with the body colour,
   so limbs do not darken). ffmpeg `minterpolate` moves the colour from A's pose to B's
   pose along motion paths, so limbs travel instead of ghosting. Samples are taken at eased
   times (smoothstep), so the change starts and ends gently.
3. **Silhouette:** the shape fades with a smooth ordered (Bayer) dither. GIF transparency is
   all-or-nothing, so a plain fade would make a whole area pop at once. The dither lets
   each pixel switch on at its own point in the fade.

## Checks

Mean absolute difference between neighbouring frames (0-255 scale):

| Item | Largest step |
|---|---|
| Loops (idle, working, happy, asking) | 7.2 to 8.9 |
| Transitions (all 12) | about 4.7 |

Loop seams (last frame to first): 2.5 to 6.3, within the normal frame-to-frame range.

## Known trade-offs

- The dithered fade shows a fine stipple pattern on the edges of limbs during a transition.
  It is the cost of a 1-bit GIF. A WebP or APNG output, or a per-pixel alpha in the pet, would
  remove it.
- The motion bridge works best when the poses are close. Large changes (for example the raised
  arms of `happy` to the sparks of `working`) rely on the motion estimate, and a little blur can show.

## Used by the pet

The live pet now plays these files (see `pet.md`, "Prototype 2.0 sprites"). Note: the GIFs
store 28 ms as 20 ms (GIF timing is whole centiseconds), so the pet uses its own
`V2_FRAME_MS = 28` instead of the file's value.
