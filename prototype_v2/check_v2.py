from pathlib import Path
from PIL import Image, ImageSequence
import numpy as np
HERE = Path(__file__).resolve().parent
def fr(p):
    return [f.convert("RGBA") for f in ImageSequence.Iterator(Image.open(p))]
res = []
for p in sorted((HERE / "out" / "transitions").glob("*.gif")):
    t = [np.asarray(f, dtype=float) for f in fr(p)]
    res.append((round(max(np.abs(t[i + 1] - t[i]).mean() for i in range(len(t) - 1)), 2), p.name))
print("worst transition steps:", sorted(res, reverse=True)[:3])
seq = [fr(HERE / "out" / "rotom_happy_v2.gif")[-1]] + fr(HERE / "out" / "transitions" / "happy_to_working.gif") + [fr(HERE / "out" / "rotom_working_v2.gif")[0]]
W = 128
sheet = Image.new("RGBA", (W * len(seq), W), (40, 40, 40, 255))
for i, f in enumerate(seq):
    t = f.resize((W, W), Image.LANCZOS)
    sheet.paste(t, (W * i, 0), t)
sheet.save(HERE / "preview_happy_to_working.png")
print("sheet saved")
