"""
Draws one size chart as a JPEG (size_guides.py, owner 2026-12-18): 1200 x 1600 (3:4, like Ozon's clothing
photos), white, everything in Russian:

  brand line, "ТАБЛИЦА РАЗМЕРОВ", "<Женщины|Мужчины> · <category>"
  "КАК ИЗМЕРИТЬ": the brand's measurement drawing (H&M) on the left, the numbered steps on the right
  the table(s): dark header row, striped rows, each with its title (e.g. "Обычная длина")
  the notes, small and grey

The content is drawn at a scale that fits the page (1.0 down to MIN_SCALE); a column too narrow for its text
wraps it. Pure apart from reading fonts / the drawing and writing the file. Fonts: Arial (Cyrillic) from
C:\\Windows\\Fonts, else Segoe UI, else DejaVu, else Pillow's default.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 1600
MARGIN = 70
MIN_SCALE = 0.5
QUALITY = 92
INK = (20, 20, 20)
GREY = (95, 95, 95)
LIGHT = (243, 243, 243)
LINE = (210, 210, 210)
HEAD_BG = (28, 28, 28)
ACCENT = {"H&M": (204, 7, 30), "M&S": (0, 86, 63)}
BRAND_TEXT = {"H&M": "H&M", "M&S": "MARKS & SPENCER"}

FONT_DIRS = [Path(r"C:\Windows\Fonts"), Path("/usr/share/fonts/truetype/dejavu")]
REGULAR = ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"]
BOLD = ["arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf"]
_FONTS = {}


def font(size, bold=False):
    size = max(8, int(round(size)))
    key = (size, bold)
    if key not in _FONTS:
        f = None
        for name in (BOLD if bold else REGULAR):
            for d in FONT_DIRS:
                p = d / name
                if p.exists():
                    f = ImageFont.truetype(str(p), size)
                    break
            if f:
                break
        _FONTS[key] = f or ImageFont.load_default()
    return _FONTS[key]


def text_w(draw, s, f):
    return draw.textlength(s or "", font=f)


def wrap(draw, s, f, width):
    """Words onto lines no wider than `width` (a single long word stays on its own line)."""
    out = []
    for para in str(s or "").split("\n"):
        line = ""
        for word in para.split():
            cand = f"{line} {word}".strip()
            if line and text_w(draw, cand, f) > width:
                out.append(line)
                line = word
            else:
                line = cand
        out.append(line)
    return out


class Canvas:
    """Draws top-down at a scale; with draw=None only measures (the height)."""

    def __init__(self, scale, img=None):
        self.s = scale
        self.img = img
        self.d = ImageDraw.Draw(img) if img is not None else ImageDraw.Draw(Image.new("RGB", (W, 10)))
        self.y = MARGIN

    def px(self, v):
        return int(round(v * self.s))

    def text(self, x, s, size, bold=False, fill=INK, width=None, gap=1.25):
        f = font(self.px(size), bold)
        lines = wrap(self.d, s, f, width) if width else [s]
        lh = self.px(size * gap)
        for ln in lines:
            if self.img is not None:
                self.d.text((x, self.y), ln, font=f, fill=fill)
            self.y += lh
        return len(lines)


def _table(cv, rows, x0, width):
    """One table; the first row is the header. Column widths follow the text, the first column a bit wider."""
    if not rows:
        return
    ncol = max(len(r) for r in rows)
    rows = [list(r) + [""] * (ncol - len(r)) for r in rows]
    fs = 26 if ncol <= 6 else (23 if ncol <= 8 else 20)
    fb, fr = font(cv.px(fs), True), font(cv.px(fs), False)
    pad = cv.px(14)
    need = [max(text_w(cv.d, r[c], fb if (i == 0 or c == 0) else fr) for i, r in enumerate(rows)) + 2 * pad
            for c in range(ncol)]
    # a header wider than its column wraps; give each column at least its widest value, then share the rest
    vals = [max([text_w(cv.d, r[c], fb if c == 0 else fr) for r in rows[1:]] or [0]) + 2 * pad
            for c in range(ncol)]
    base = sum(vals)
    if base >= width:
        widths = [width * v / base for v in vals]
    else:
        extra = width - base
        want = [max(0, n - v) for n, v in zip(need, vals)]
        tw = sum(want)
        widths = [v + (extra * w / tw if tw else extra / ncol) for v, w in zip(vals, want)]
        if tw and tw < extra:
            widths = [v + w + (extra - tw) / ncol for v, w in zip(vals, want)]
    lh = cv.px(fs * 1.25)
    for i, r in enumerate(rows):
        f_row = [fb if (i == 0 or c == 0) else fr for c in range(ncol)]
        cells = [wrap(cv.d, r[c], f_row[c], max(10, widths[c] - 2 * pad)) for c in range(ncol)]
        h = max(len(c) for c in cells) * lh + 2 * cv.px(12)
        if cv.img is not None:
            bg = HEAD_BG if i == 0 else (LIGHT if i % 2 == 0 else (255, 255, 255))
            cv.d.rectangle([x0, cv.y, x0 + width, cv.y + h], fill=bg)
            x = x0
            for c in range(ncol):
                lines = cells[c]
                ty = cv.y + (h - len(lines) * lh) / 2
                for ln in lines:
                    tw_ = text_w(cv.d, ln, f_row[c])
                    cv.d.text((x + (widths[c] - tw_) / 2, ty), ln, font=f_row[c],
                              fill=(255, 255, 255) if i == 0 else INK)
                    ty += lh
                x += widths[c]
            cv.d.line([x0, cv.y + h, x0 + width, cv.y + h], fill=LINE, width=1)
        cv.y += h


def _layout(chart, cv):
    left, width = MARGIN, W - 2 * MARGIN
    brand = chart.get("brand")
    cv.text(left, BRAND_TEXT.get(brand, brand or ""), 34, bold=True, fill=ACCENT.get(brand, INK))
    cv.y += cv.px(6)
    cv.text(left, "ТАБЛИЦА РАЗМЕРОВ", 62, bold=True)
    cv.text(left, chart.get("title") or "", 38, fill=GREY, width=width)
    if chart.get("subtitle"):
        cv.text(left, chart["subtitle"], 26, fill=GREY, width=width)
    cv.y += cv.px(18)
    if cv.img is not None:
        cv.d.line([left, cv.y, left + width, cv.y], fill=INK, width=max(1, cv.px(3)))
    cv.y += cv.px(30)

    steps = [(a, b) for a, b in chart.get("steps") or [] if a or b]
    drawing = chart.get("drawing")
    if steps or drawing:
        cv.text(left, "КАК ИЗМЕРИТЬ", 32, bold=True)
        cv.y += cv.px(10)
        top = cv.y
        tx, tw = left, width
        dh = 0
        if drawing and Path(drawing).exists():
            try:
                im = Image.open(drawing).convert("RGBA")
                crop = chart.get("drawing_crop")
                if crop and 0 < crop < 1:   # H&M's maternity drawings: the regular figure is the left half
                    im = im.crop((0, 0, max(1, int(im.width * crop)), im.height))
                dw = cv.px(300)
                dh = int(im.height * dw / im.width)
                if dh > cv.px(460):
                    dh = cv.px(460)
                    dw = int(im.width * dh / im.height)
                if cv.img is not None:
                    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                    bg.alpha_composite(im)
                    cv.img.paste(bg.convert("RGB").resize((dw, dh), Image.LANCZOS), (left, top))
                tx, tw = left + dw + cv.px(40), width - dw - cv.px(40)
            except OSError:
                dh = 0
        for n, (title, desc) in enumerate(steps, 1):
            r = cv.px(19)
            if cv.img is not None:
                cy = cv.y + r
                cv.d.ellipse([tx, cy - r, tx + 2 * r, cy + r], outline=INK, width=max(1, cv.px(2)))
                f = font(cv.px(22), True)
                cv.d.text((tx + r - text_w(cv.d, str(n), f) / 2, cy - cv.px(13)), str(n), font=f, fill=INK)
            x = tx + 2 * r + cv.px(18)
            if title:
                cv.text(x, title, 27, bold=True, width=tw - (x - tx))
            if desc:
                cv.text(x, desc, 25, width=tw - (x - tx))
            cv.y += cv.px(12)
        cv.y = max(cv.y, top + dh) + cv.px(26)

    for b in chart.get("blocks") or []:
        if b.get("title"):
            cv.text(left, b["title"], 30, bold=True, width=width)
            cv.y += cv.px(6)
        _table(cv, b["rows"], left, width)
        cv.y += cv.px(30)
    for n in chart.get("notes") or []:
        cv.text(left, n, 22, fill=GREY, width=width)
        cv.y += cv.px(6)
    return cv.y + MARGIN // 2


def fit_scale(chart):
    """The largest scale (1.0 down to MIN_SCALE, steps of 0.05) at which the chart fits the page height."""
    s = 1.0
    while s > MIN_SCALE and _layout(chart, Canvas(s)) > H:
        s = round(s - 0.05, 2)
    return s


def render(chart, path):
    """chart = {brand, title, subtitle, steps [(title, text)], blocks [{title, rows}], notes, drawing} in
    Russian -> JPEG at `path` (W x H). -> the scale used."""
    s = fit_scale(chart)
    img = Image.new("RGB", (W, H), (255, 255, 255))
    _layout(chart, Canvas(s, img))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=QUALITY, optimize=True)
    return s
