"""
Draws one size chart as a JPEG (size_guides.py, owner 2026-12-18): 1200 x 1600 (3:4, like Ozon's clothing
photos), white, everything in Russian. It is a product photo, so it is laid out to look good (owner 2026-12-18:
"These will be a product photo so they should look attractive, add HM and MS logos on top instead of text and
under that write sth like Marks and spencer collection size chart"):

Black, white and grey except the logo and the drawing's red measurement lines (owner 2026-12-19: "only the logo
and lines near the body shape are in colour", M&S lines red too):

  a thin dark bar at the top and bottom edge
  the brand's logo (size_guide_assets/), "Таблица размеров коллекции <brand>" and a dark badge "Женщины · Брюки"
  a light grey panel: the measurement drawing on a white card on the left, "КАК ИЗМЕРИТЬ" and the numbered step
  titles (filled dark circles; a step the drawing has no marker for gets a dot) beside it
  the table(s): dark header row, rounded corners, light striped rows, the "Российский размер" column light grey
  and bold

No small text (owner 2026-12-18: "these will be product photos no small text, either make em bigger or remove if
not needed"): size_guides.photo_chart leaves out the step descriptions and footnotes, the text sizes below are
large, and photo_stats() gives the smallest text on the photo, which the build and the size-charts check hold to
MIN_PX. The content is drawn at the largest scale that fits (MAX_SCALE down to MIN_SCALE) and centred vertically;
a column too narrow for its text wraps it. Pure apart from reading fonts / the logo / the drawing and writing the file.
Fonts: Segoe UI, else Arial (both Cyrillic) from C:\\Windows\\Fonts, else DejaVu, else Pillow's default.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1200, 1600
MARGIN = 70
EDGE = 12                 # the brand-coloured bar at the top and bottom edge
MAX_SCALE = 1.15
MIN_SCALE = 0.7
QUALITY = 92
INK = (24, 24, 24)
GREY = (100, 100, 100)
PANEL = (245, 245, 245)
LINE = (222, 222, 222)
WHITE = (255, 255, 255)
# Owner 2026-12-19: "only the logo and lines near the body shape are in colour. all other parts black white and
# grey". The colour is the logo and the body drawing's measurement lines, which stay H&M's red on both brands'
# charts (owner: "make MS lines red also"); bars, badge, heading, step circles and table header are DARK, the
# Russian size column a light grey. ACCENT is only the text fallback when a logo file is missing.
ACCENT = {"H&M": (204, 7, 30), "M&S": (0, 86, 63)}
DARK = INK
RU_TINT = (232, 232, 232)    # the Russian size column
STRIPE = (247, 247, 247)
BRAND_TEXT = {"H&M": "H&M", "M&S": "MARKS & SPENCER"}       # only when the logo file is missing
ASSETS = Path(__file__).resolve().parent / "size_guide_assets"
LOGO_FILE = {"H&M": "hm_logo.png", "M&S": "ms_logo.png"}
LOGO_H = {"H&M": 118, "M&S": 92}                             # the M&S mark is wide and thin, H&M's tall
DRAWING_MAX_H = 300   # a tall drawing's height on its card (scale 1)
WIDE_DRAWING_W = 440  # a wide drawing's width
# Text sizes at scale 1 (owner 2026-12-18: "these will be product photos no small text"): no footnotes, no step
# descriptions (size_guides.photo_chart), everything else large; MIN_PX is the smallest text allowed on the photo.
STEP_PX = 34
HEADING_PX = 30   # "КАК ИЗМЕРИТЬ"
SUBTITLE_PX = 30
NOTE_PX = 28
TABLE_PX = {1: 32, 2: 32, 3: 32, 4: 32, 5: 30, 6: 29, 7: 27, 8: 25, 9: 24}   # body text by number of columns
MIN_PX = 21
SIDEWAYS_MAX_ROWS = 6     # a two-column table this short (M&S leg lengths) is laid out sideways

FONT_DIRS = [Path(r"C:\Windows\Fonts"), Path("/usr/share/fonts/truetype/dejavu")]
REGULAR = ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"]
BOLD = ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
_FONTS = {}
_LOGOS = {}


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


def logo(brand):
    """The brand's logo (RGBA) or None when the file is missing / unreadable."""
    if brand not in _LOGOS:
        im = None
        name = LOGO_FILE.get(brand)
        if name and (ASSETS / name).is_file():
            try:
                im = Image.open(ASSETS / name).convert("RGBA")
            except OSError:
                im = None
        _LOGOS[brand] = im
    return _LOGOS[brand]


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
    """Draws top-down at a scale; with img=None only measures (the height)."""

    def __init__(self, scale, img=None, top=MARGIN):
        self.s = scale
        self.img = img
        self.draw = img is not None
        self.d = ImageDraw.Draw(img) if img is not None else ImageDraw.Draw(Image.new("RGB", (W, 10)))
        self.y = top
        self.min_px = None   # the smallest text drawn (measured too)

    def px(self, v):
        return int(round(v * self.s))

    def font(self, size, bold=False):
        """The font for `size` at this scale, noting the smallest text size used."""
        px = self.px(size)
        self.min_px = px if self.min_px is None else min(self.min_px, px)
        return font(px, bold)

    def text(self, x, s, size, bold=False, fill=INK, width=None, gap=1.3, center=False):
        f = self.font(size, bold)
        lines = wrap(self.d, s, f, width) if width else [s]
        lh = self.px(size * gap)
        for ln in lines:
            if self.draw:
                lx = x + (width - text_w(self.d, ln, f)) / 2 if center and width else x
                self.d.text((lx, self.y), ln, font=f, fill=fill)
            self.y += lh
        return len(lines)


def _header(cv, chart, left, width):
    brand = chart.get("brand")
    accent = ACCENT.get(brand, INK)
    im = logo(brand)
    if im is not None:
        lh = cv.px(LOGO_H.get(brand, 100))
        lw = int(im.width * lh / im.height)
        if cv.draw:
            cv.img.paste(im.resize((lw, lh), Image.LANCZOS), (int(left + (width - lw) / 2), cv.y),
                         im.resize((lw, lh), Image.LANCZOS))
        cv.y += lh + cv.px(26)
    else:
        cv.text(left, BRAND_TEXT.get(brand, brand or ""), 44, bold=True, fill=accent, width=width, center=True)
        cv.y += cv.px(10)
    line, size = chart.get("collection") or "", 40
    while size > 26 and text_w(cv.d, line, font(cv.px(size), True)) > width:   # always one line
        size -= 1
    cv.text(left, line, size, bold=True, width=width, center=True, gap=1.25)
    cv.y += cv.px(16)
    title = chart.get("title") or ""
    accent = DARK   # only the logo keeps its colour
    if title:   # the badge: "Женщины · Брюки" in white on dark
        f = cv.font(29, True)
        tw = text_w(cv.d, title, f)
        padx, h = cv.px(30), cv.px(29 * 1.75)
        bw = min(width, tw + 2 * padx)
        x0 = left + (width - bw) / 2
        if cv.draw:
            cv.d.rounded_rectangle([x0, cv.y, x0 + bw, cv.y + h], radius=h // 2, fill=accent)
            bbox = cv.d.textbbox((0, 0), title, font=f)
            cv.d.text((x0 + (bw - tw) / 2, cv.y + (h - (bbox[3] + bbox[1])) / 2), title, font=f, fill=WHITE)
        cv.y += h + cv.px(16)
    if chart.get("subtitle"):
        cv.text(left, chart["subtitle"], SUBTITLE_PX, fill=GREY, width=width, center=True)
    cv.y += cv.px(28)


def _drawing(chart):
    path = chart.get("drawing")
    if not path or not Path(path).exists():
        return None
    try:
        im = Image.open(path).convert("RGBA")
    except OSError:
        return None
    crop = chart.get("drawing_crop")
    if crop and 0 < crop < 1:   # H&M's maternity drawings: the regular figure is the left half
        im = im.crop((0, 0, max(1, int(im.width * crop)), im.height))
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    return bg.convert("RGB")


def _step_rows(cv, chart, tx, tw, steps, numbers):
    """The numbered step titles from cv.y (filled dark circles; a dot for a step without a marker)."""
    accent = DARK
    for i, (title, desc) in enumerate(steps):
        n = numbers[i] if numbers and i < len(numbers) else (i + 1 if not numbers else None)
        r = cv.px(STEP_PX * 0.72)
        lh = cv.px(STEP_PX * 1.3)
        if cv.draw:
            cy = cv.y + lh / 2
            if n is None:   # a step the drawing has no marker for
                rr = cv.px(9)
                cv.d.ellipse([tx + r - rr, cy - rr, tx + r + rr, cy + rr], fill=accent)
            else:
                cv.d.ellipse([tx, cy - r, tx + 2 * r, cy + r], fill=accent)
                f = cv.font(STEP_PX * 0.8, True)
                bbox = cv.d.textbbox((0, 0), str(n), font=f)
                cv.d.text((tx + r - (bbox[2] + bbox[0]) / 2, cy - (bbox[3] + bbox[1]) / 2), str(n), font=f,
                          fill=WHITE)
        x = tx + 2 * r + cv.px(20)
        if title:
            cv.text(x, title, STEP_PX, bold=True, width=tw - (x - tx), gap=1.3)
        if desc:
            cv.text(x, desc, NOTE_PX, fill=(60, 60, 60), width=tw - (x - tx), gap=1.3)
        cv.y += cv.px(16)
    cv.y -= cv.px(16)


def _steps_body(cv, chart, left, width, steps, numbers):
    """The panel's content from cv.y: the drawing on a white card at the left (a tall one DRAWING_MAX_H high, a
    wide one, H&M's feet, WIDE_DRAWING_W wide), the heading and the steps beside it, centred on its height.
    -> the bottom y."""
    accent = DARK
    pad = cv.px(30)
    x0, inner = left + pad, width - 2 * pad
    cv.y += pad
    top = cv.y
    im = _drawing(chart)
    tx, tw, card_h = x0, inner, 0
    if im is not None:
        cpad = cv.px(14)
        if im.width > 1.25 * im.height:
            dw = cv.px(WIDE_DRAWING_W)
            dh = int(im.height * dw / im.width)
        else:
            dh = cv.px(DRAWING_MAX_H)
            dw = int(im.width * dh / im.height)
        if dh > cv.px(DRAWING_MAX_H):
            dh = cv.px(DRAWING_MAX_H)
            dw = int(im.width * dh / im.height)
        card_h = dh + 2 * cpad
        if cv.draw:
            cv.d.rounded_rectangle([x0, top, x0 + dw + 2 * cpad, top + card_h], radius=cv.px(16), fill=WHITE)
            cv.img.paste(im.resize((dw, dh), Image.LANCZOS), (x0 + cpad, top + cpad))
        tx = x0 + dw + 2 * cpad + cv.px(40)
        tw = inner - (tx - x0)
    probe = Canvas(cv.s, None, top=0)   # the heading and steps' height, to centre them on the card
    probe.text(tx, "КАК ИЗМЕРИТЬ", HEADING_PX, bold=True)
    probe.y += cv.px(14)
    _step_rows(probe, chart, tx, tw, steps, numbers)
    cv.y = top + max(0, (card_h - probe.y) // 2)
    cv.text(tx, "КАК ИЗМЕРИТЬ", HEADING_PX, bold=True, fill=accent)
    cv.y += cv.px(14)
    _step_rows(cv, chart, tx, tw, steps, numbers)
    return max(cv.y, top + card_h) + pad


def _steps(cv, chart, left, width):
    steps = [(a, b) for a, b in chart.get("steps") or [] if a or b]
    if not steps and not chart.get("drawing"):
        return
    numbers = chart.get("step_numbers")
    y0 = cv.y
    probe = Canvas(cv.s, None, top=y0)
    bottom = _steps_body(probe, chart, left, width, steps, numbers)
    if cv.draw:
        cv.d.rounded_rectangle([left, y0, left + width, bottom], radius=cv.px(24), fill=PANEL)
    cv.y = y0
    _steps_body(cv, chart, left, width, steps, numbers)
    cv.y = bottom + cv.px(30)


def _table(cv, rows, x0, width, brand, ru_col=None):
    """One table; the first row is the header. Column widths follow the text; the Russian size column is tinted."""
    if not rows:
        return
    accent = DARK
    tint = RU_TINT
    ncol = max(len(r) for r in rows)
    rows = [list(r) + [""] * (ncol - len(r)) for r in rows]
    fs = TABLE_PX[min(ncol, max(TABLE_PX))]
    fb, fr = cv.font(fs, True), cv.font(fs, False)
    hf = cv.font(fs - 3, True)
    pad = cv.px(12)

    def cell_font(i, c):
        return hf if i == 0 else (fb if c in (0, ru_col) else fr)

    need = [max(text_w(cv.d, r[c], cell_font(i, c)) for i, r in enumerate(rows)) + 2 * pad for c in range(ncol)]
    # a header wider than its column wraps; give each column at least its widest value and the header's longest
    # word (a word never breaks), then share the rest
    vals = [max([text_w(cv.d, r[c], cell_font(1, c)) for r in rows[1:]]
                + [text_w(cv.d, w, hf) for w in rows[0][c].split()] + [0]) + 2 * pad for c in range(ncol)]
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
    radius = cv.px(14)
    top = cv.y
    n = len(rows)
    for i, r in enumerate(rows):
        fonts = [cell_font(i, c) for c in range(ncol)]
        lh = cv.px((fs - 3 if i == 0 else fs) * 1.28)
        cells = [wrap(cv.d, r[c], fonts[c], max(10, widths[c] - 2 * pad)) for c in range(ncol)]
        h = max(len(c) for c in cells) * lh + 2 * cv.px(13 if i == 0 else 10)
        if cv.draw:
            y0, y1 = cv.y, cv.y + h
            if i == 0:
                cv.d.rounded_rectangle([x0, y0, x0 + width, y1], radius=radius, fill=accent,
                                       corners=(True, True, False, False))
            else:
                bg = STRIPE if i % 2 == 0 else WHITE
                last = i == n - 1
                if last:
                    cv.d.rounded_rectangle([x0, y0, x0 + width, y1], radius=radius, fill=bg,
                                           corners=(False, False, True, True))
                else:
                    cv.d.rectangle([x0, y0, x0 + width, y1], fill=bg)
                if ru_col is not None:
                    cx = x0 + sum(widths[:ru_col])
                    cv.d.rectangle([cx, y0, cx + widths[ru_col], y1], fill=tint)
            x = x0
            for c in range(ncol):
                lines = cells[c]
                ty = cv.y + (h - len(lines) * lh) / 2
                color = WHITE if i == 0 else INK
                for ln in lines:
                    cv.d.text((x + (widths[c] - text_w(cv.d, ln, fonts[c])) / 2, ty), ln, font=fonts[c], fill=color)
                    ty += lh
                x += widths[c]
        cv.y += h
    if cv.draw:   # a thin frame round the body
        cv.d.rounded_rectangle([x0, top, x0 + width, cv.y], radius=radius, outline=LINE, width=max(1, cv.px(2)))


def _layout(chart, cv):
    left, width = MARGIN, W - 2 * MARGIN
    _header(cv, chart, left, width)
    _steps(cv, chart, left, width)
    for b in chart.get("blocks") or []:
        if b.get("title"):
            cv.text(left, b["title"], 29, bold=True, width=width)
            cv.y += cv.px(6)
        rows = b["rows"]
        if b.get("ru_col") is None and rows and all(len(r) == 2 for r in rows) and \
                2 <= len(rows) - 1 <= SIDEWAYS_MAX_ROWS:
            rows = [list(c) for c in zip(*rows)]
        _table(cv, rows, left, width, chart.get("brand"), b.get("ru_col"))
        cv.y += cv.px(28)
    for n in chart.get("notes") or []:
        cv.text(left, n, NOTE_PX, fill=GREY, width=width, gap=1.3)
        cv.y += cv.px(6)
    return cv.y + MARGIN // 2


def fit_scale(chart):
    """The largest scale (MAX_SCALE down to MIN_SCALE, steps of 0.05) at which the chart fits the page height."""
    s = MAX_SCALE
    while s > MIN_SCALE and _layout(chart, Canvas(s)) > H - EDGE:
        s = round(s - 0.05, 2)
    return s


def photo_stats(chart):
    """{scale, min_text_px (the smallest text on the photo, in pixels), fits (the content fits the page)}."""
    s = fit_scale(chart)
    cv = Canvas(s)
    bottom = _layout(chart, cv)
    return {"scale": s, "min_text_px": cv.min_px, "fits": bottom <= H - EDGE}


def render(chart, path):
    """chart = {brand, title, collection, subtitle, steps [(title, text)], step_numbers, blocks [{title, rows,
    ru_col}], notes, drawing, drawing_crop} in Russian -> JPEG at `path` (W x H). -> the scale used."""
    s = fit_scale(chart)
    height = _layout(chart, Canvas(s)) - MARGIN   # content from MARGIN on
    top = max(MARGIN, (H - height) // 2)          # centred when there is room
    img = Image.new("RGB", (W, H), WHITE)
    accent = DARK
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, EDGE], fill=accent)
    d.rectangle([0, H - EDGE, W, H], fill=accent)
    _layout(chart, Canvas(s, img, top=top))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=QUALITY, optimize=True)
    return s
