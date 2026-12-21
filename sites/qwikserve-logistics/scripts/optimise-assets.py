"""One-off asset optimisation (Dec 2026 performance pass).
Photos: at most 1280px wide, WebP q72, with a 640px "-small" copy for srcset.
Fonts: Archivo TTF -> subset Latin WOFF2 (needs the brotli module).
Logos were resized separately to 110px tall. Films: 960x540 H.264, CRF 30, no audio.
Each file is only replaced when the new one is smaller."""
import glob, os, subprocess, sys
from PIL import Image
from fontTools import subset
A = os.path.join(os.path.dirname(__file__), "..", "src", "assets")
def save_if_smaller(img, path, q):
    tmp = path + ".tmp.webp"; img.save(tmp, "WEBP", quality=q, method=6)
    if not os.path.exists(path) or os.path.getsize(tmp) < os.path.getsize(path): os.replace(tmp, path); return True
    os.remove(tmp); return False
saved = 0
for p in sorted(glob.glob(os.path.join(A, "*.webp"))):
    name = os.path.basename(p)
    if name.startswith("logo-") or name.endswith("-small.webp"): continue
    before = os.path.getsize(p); im = Image.open(p).convert("RGB")
    if im.width > 1280: im = im.resize((1280, round(im.height * 1280 / im.width)), Image.LANCZOS)
    save_if_smaller(im, p, 72)
    small = p[:-5] + "-small.webp"
    if name.split("-")[0] in ("sector", "stock", "field", "guide", "home", "rider") and im.width > 640:
        save_if_smaller(im.resize((640, round(im.height * 640 / im.width)), Image.LANCZOS), small, 70)
    saved += before - os.path.getsize(p)
print("photos saved", saved // 1024, "KB")
for w in ("regular", "semibold", "extrabold"):
    src = os.path.join(A, f"archivo_{w}.ttf"); out = os.path.join(A, f"archivo_{w}.woff2")
    opts = subset.Options(); opts.flavor = "woff2"; opts.layout_features = ["*"]
    f = subset.load_font(src, opts); s = subset.Subsetter(opts)
    s.populate(unicodes=list(range(0x20, 0x7F)) + list(range(0xA0, 0x180)) + [0x2013, 0x2014, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2026, 0x20B9, 0x2192, 0x2191, 0x00B7])
    s.subset(f); subset.save_font(f, out, opts); print(out, os.path.getsize(out))
for film in ("home-field-film", "rider-field-film"):
    src = os.path.join(A, film + ".mp4"); tmp = src + ".tmp.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", "scale=960:-2", "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp], check=True)
    if os.path.getsize(tmp) < os.path.getsize(src): os.replace(tmp, src)
    else: os.remove(tmp)
    print(film, os.path.getsize(src))
