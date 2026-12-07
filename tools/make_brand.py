"""Draw the integration's brand images (original artwork, no Thinkware marks).

Draws at 4x and downsamples with LANCZOS for clean anti-aliased edges.
Outputs (into the folder given as argv[1]):
  brand/icon.png 256, icon@2x.png 512, dark_icon(.png/@2x) for dark theme,
  brand/logo.png (h=128), logo@2x.png (h=256), dark_logo variants,
  and images/banner.png 1280x640 for the README / GitHub social preview.
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = sys.argv[1]
SS = 4  # supersampling factor

# Palette
BODY_LIGHT = (31, 41, 55)       # charcoal body on light backgrounds
BODY_DARK = (229, 231, 235)     # light body on dark backgrounds
RING = (75, 85, 99)
LENS_A = (14, 165, 233)         # lens glass gradient outer
LENS_B = (12, 74, 110)          # lens glass gradient inner
REC = (239, 68, 68)
BADGE = (34, 197, 94)           # green "downloaded" badge
WHITE = (255, 255, 255)


def radial(size, c_out, c_in):
    """Square image with a radial gradient from c_in (centre) to c_out (edge)."""
    img = Image.new("RGB", (size, size))
    px = img.load()
    r = size / 2
    for y in range(size):
        for x in range(size):
            d = min(1.0, ((x - r) ** 2 + (y - r) ** 2) ** 0.5 / r)
            px[x, y] = tuple(int(c_in[i] + (c_out[i] - c_in[i]) * d) for i in range(3))
    return img


def draw_icon(px: int, body) -> Image.Image:
    """Dash cam glyph: windscreen mount, body, big lens, REC dot, download badge."""
    S = px * SS
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = S / 100  # work in a 100x100 grid

    # Windscreen mount: stem + suction pad at the top
    d.rounded_rectangle([42 * u, 8 * u, 58 * u, 16 * u], radius=3 * u, fill=body)
    d.rectangle([47 * u, 14 * u, 53 * u, 26 * u], fill=body)

    # Body
    d.rounded_rectangle([8 * u, 24 * u, 92 * u, 80 * u], radius=16 * u, fill=body)

    # Lens: ring, gradient glass, highlight
    cx, cy, rr = 50 * u, 52 * u, 22 * u
    d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=RING)
    gr = int(16 * u)
    glass = radial(gr * 2, LENS_A, LENS_B).convert("RGBA")
    mask = Image.new("L", (gr * 2, gr * 2), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, gr * 2 - 1, gr * 2 - 1], fill=255)
    im.paste(glass, (int(cx - gr), int(cy - gr)), mask)
    d.ellipse([cx - 9 * u, cy - 10 * u, cx - 3 * u, cy - 4 * u], fill=(255, 255, 255, 200))

    # REC dot, top-left of the body
    d.ellipse([16 * u, 32 * u, 24 * u, 40 * u], fill=REC)

    # Download badge, bottom-right, with a cut-out ring so it reads on any body
    bx, by, br = 80 * u, 80 * u, 18 * u
    cut = Image.new("L", (S, S), 0)
    ImageDraw.Draw(cut).ellipse([bx - br - 4 * u, by - br - 4 * u, bx + br + 4 * u, by + br + 4 * u], fill=255)
    a = im.getchannel("A")
    a.paste(0, mask=cut)
    im.putalpha(a)
    d = ImageDraw.Draw(im)
    d.ellipse([bx - br, by - br, bx + br, by + br], fill=BADGE)
    # Arrow: shaft + head, then a tray line
    w = 3.2 * u
    d.rounded_rectangle([bx - w, by - 11 * u, bx + w, by + 2 * u], radius=w, fill=WHITE)
    d.polygon([(bx - 9 * u, by - 1 * u), (bx + 9 * u, by - 1 * u), (bx, by + 8 * u)], fill=WHITE)
    d.rounded_rectangle([bx - 10 * u, by + 9.5 * u, bx + 10 * u, by + 13 * u], radius=2 * u, fill=WHITE)

    return im.resize((px, px), Image.LANCZOS)


def font(size, bold=True):
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(os.path.join("C:/Windows/Fonts", name), size)


def draw_logo(h: int, body, text) -> Image.Image:
    """Icon + 'Dash Cam Sync / for Thinkware' wordmark, transparent, trimmed."""
    H = h * SS
    icon = draw_icon(h, body).resize((H, H), Image.LANCZOS)
    f = font(int(H * 0.40))
    f2 = font(int(H * 0.22), bold=False)
    word, sub = "Dash Cam Sync", "for Thinkware"
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    tw = int(max(probe.textlength(word, font=f), probe.textlength(sub, font=f2)))
    x0 = H + int(H * 0.16)
    W = x0 + tw + SS
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.alpha_composite(icon, (0, 0))
    dd = ImageDraw.Draw(im)
    dd.text((x0, int(H * 0.50)), word, font=f, fill=text, anchor="ls")
    dd.text((x0 + int(H * 0.01), int(H * 0.60)), sub, font=f2, fill=text + (190,), anchor="lt")
    im = im.resize((W // SS, h), Image.LANCZOS)
    im = im.crop(im.getbbox())
    # Home Assistant requires the logo's shortest side to be at least 128 px
    # (256 px for @2x); trimming can take it just under, so pad back up.
    if im.height < h:
        padded = Image.new("RGBA", (im.width, h), (0, 0, 0, 0))
        padded.alpha_composite(im, (0, (h - im.height) // 2))
        im = padded
    return im


def banner() -> Image.Image:
    """1280x640 README / social preview card."""
    W, Hh = 1280, 640
    bg = Image.new("RGB", (W, Hh))
    px = bg.load()
    top, bot = (15, 23, 42), (30, 41, 59)
    for y in range(Hh):
        c = tuple(int(top[i] + (bot[i] - top[i]) * y / Hh) for i in range(3))
        for x in range(W):
            px[x, y] = c
    im = bg.convert("RGBA")
    # Soft glow behind the icon
    glow = Image.new("RGBA", (W, Hh), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([60, 150, 440, 530], fill=(14, 165, 233, 70))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(60)))
    im.alpha_composite(draw_icon(320, BODY_DARK), (90, 160))
    d = ImageDraw.Draw(im)
    d.text((480, 180), "FOR HOME ASSISTANT", font=font(26), fill=(56, 189, 248))
    d.text((476, 215), "Thinkware", font=font(84), fill=WHITE)
    d.text((476, 305), "Dash Cam Sync", font=font(84), fill=WHITE)
    d.text((480, 430), "Saves new clips to your NAS when the car gets home.", font=font(28, False), fill=(203, 213, 225))
    d.text((480, 470), "Local Wi-Fi only · no cloud · no account", font=font(28, False), fill=(148, 163, 184))
    d.text((480, 540), "Unofficial · not affiliated with Thinkware", font=font(22, False), fill=(100, 116, 139))
    return im.convert("RGB")


brand = os.path.join(OUT, "custom_components", "thinkware_dashcam", "brand")
images = os.path.join(OUT, "images")
os.makedirs(brand, exist_ok=True)
os.makedirs(images, exist_ok=True)

for prefix, body, text in (("", BODY_LIGHT, BODY_LIGHT), ("dark_", BODY_DARK, BODY_DARK)):
    draw_icon(256, body).save(os.path.join(brand, f"{prefix}icon.png"), optimize=True)
    draw_icon(512, body).save(os.path.join(brand, f"{prefix}icon@2x.png"), optimize=True)
    draw_logo(128, body, text).save(os.path.join(brand, f"{prefix}logo.png"), optimize=True)
    draw_logo(256, body, text).save(os.path.join(brand, f"{prefix}logo@2x.png"), optimize=True)

banner().save(os.path.join(images, "banner.png"), optimize=True)
print("ok")
