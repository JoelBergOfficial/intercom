"""
make_icon.py  -  draws Intercom's app icon into assets/Intercom.icns and assets/icon.png: green sound waves coming off a
dot on a near-black square. Run by build_app.sh; you only need it yourself if you change the icon.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).parent
S = 1024
GREEN = (47, 182, 115)


def draw(full_bleed=False):
    """full_bleed: a plain square for the phone app (iOS rounds the corners itself and wants no transparency)."""
    img = Image.new("RGBA", (S, S), (16, 17, 22, 255) if full_bleed else (0, 0, 0, 0))
    if full_bleed:
        return waves(img)
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((100, 112, 924, 936), 185, fill=(0, 0, 0, 150))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((100, 100, 924, 924), 185, fill=(16, 17, 22, 255), outline=(44, 46, 58, 255), width=6)
    return waves(img)


def waves(img, cx=360, cy=512):
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((cx - 110, cy - 110, cx + 110, cy + 110), fill=GREEN + (130,))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(50)))
    d = ImageDraw.Draw(img)
    d.ellipse((cx - 62, cy - 62, cx + 62, cy + 62), fill=GREEN + (255,))
    for i, r in enumerate((170, 270, 370)):
        alpha = (255, 200, 140)[i]
        d.arc((cx - r, cy - r, cx + r, cy + r), -48, 48, fill=GREEN + (alpha,), width=46)
    return img


def main():
    phone = HERE / "App" / "Intercom" / "Assets.xcassets" / "AppIcon.appiconset"
    if phone.exists():
        draw(full_bleed=True).convert("RGB").save(phone / "icon-1024.png")
    img = draw()
    assets = HERE / "assets"
    assets.mkdir(exist_ok=True)
    img.save(assets / "icon.png")
    img.save(assets / "Intercom.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    if sys.platform != "darwin":
        return
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "Intercom.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            img.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
            img.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(assets / "Intercom.icns")], check=True)


if __name__ == "__main__":
    main()
