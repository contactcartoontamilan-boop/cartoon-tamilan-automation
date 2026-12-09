"""Episode identity, Tamil narration and mobile-safe artwork for social videos."""
from functools import lru_cache
from html import unescape
from pathlib import Path
import re
import os
import unicodedata
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from poster_generator import find_font, latin_font

REEL_OUTRO = ("இந்தத் தொடரை முழுமையாகப் படிக்க, கார்ட்டூன் தமிழன் டாட் இன் இணையதளத்துக்கு வாங்க. "
              "முழு எபிசோடையும் வீடியோவாகப் பார்க்கவும், ஆடியோ தொடராகக் கேட்கவும், "
              "யூடியூபில் கார்ட்டூன் தமிழன் ஆஃபிஷியல் சேனலைப் பாருங்க.")
READ_SITE = "CartoonTamilan.in"
CHANNEL = "Cartoon Tamilan Official"
REEL_DESCRIPTION = ("முழுத் தொடரையும் படிக்க → CartoonTamilan.in\n"
                    "முழு எபிசோடையும் வீடியோவாகப் பார்க்க அல்லது ஆடியோவாகக் கேட்க → "
                    "YouTube · Cartoon Tamilan Official")


def readable(value):
    value = str(value or "").strip()
    if "://" in value:
        value = urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]
    for _ in range(2):
        value = unquote(unescape(value))
    if "�" in value or re.search(r"%[0-9a-fA-F]{2}", value):
        return ""
    return unicodedata.normalize("NFC", " ".join(value.split()))


def sentence_end(text):
    return text.rstrip().rstrip("’”'»\"）)]").rstrip().endswith((".", "!", "?", "…", "।", "॥"))


def episode_labels(story):
    title = readable(story.get("title"))
    series = next((label for key in ("parent_title", "series_title", "series_name", "series")
                   if (label := readable(story.get(key)))), "")
    if not series:
        series = re.split(r"\s*[—–|]\s*|\s+(?=(?:எபிசோடு|episode|பகுதி|part)\s*\d)", title,
                          maxsplit=1, flags=re.I)[0].strip()
    if not series:
        series = readable(story.get("parent_url")).replace("-", " ")
    if not series:
        raise ValueError("Missing readable series title")
    episode = story.get("episode_number")
    if not episode:
        match = re.search(r"(?:எபிசோடு|episode|ep|பகுதி|part)[\s._:-]*(\d+)", title, re.I)
        episode = match.group(1) if match else None
    badge = f"எபிசோடு {episode}" if episode else "தமிழ்க் கதை"
    return series, badge


def scene_canvas(source, size, index):
    source = source.convert("RGB")
    anchors = ((.50, .46), (.32, .42), (.68, .44), (.50, .54))
    w, h = size
    if h > w and source.width > source.height * 1.25:
        # Chapter covers often have their own headline in the lower third.
        # Frame the characters above it so the new episode card has one title.
        art = source.crop((0, 0, source.width, round(source.height * .65)))
        background = ImageOps.fit(art, size).filter(ImageFilter.GaussianBlur(max(12, w//22)))
        background = ImageEnhance.Brightness(background).enhance(.55)
        # Alternate the two-shot and a close-up while retaining the original characters.
        scale, focus = ((1.88, .50), (2.2, .29), (1.73, .53), (2.2, .71))[index % 4]
        hero_width = min(round(w*scale), max(w, round(h*.64*art.width/art.height)))
        hero = art.resize((hero_width, round(hero_width*art.height/art.width)), Image.Resampling.LANCZOS)
        x = round((hero.width-w) * focus)
        hero = hero.crop((x, 0, x+w, hero.height))
        # Feather the transition into the ambient colour at both edges.
        fade = max(1, round(hero.height*.12))
        mask = Image.frombytes("L", (1,hero.height), bytes(
            round(255*min(1,y/fade,(hero.height-1-y)/fade)) for y in range(hero.height)))
        background.paste(hero, (0,round(h*.09)), mask.resize(hero.size))
        return background
    if abs(source.width / source.height - w/h) < .24:
        return ImageOps.fit(source, size, centering=anchors[index % len(anchors)])
    ambient = ImageOps.fit(source, size).filter(ImageFilter.GaussianBlur(max(12,w//27)))
    ambient = ImageEnhance.Brightness(ambient).enhance(.5)
    foreground = ImageOps.contain(source, size)
    y = round((h - foreground.height) * (.40 if h > w else .48))
    ambient.paste(foreground, ((w-foreground.width)//2, y))
    return ambient


@lru_cache(maxsize=96)
def _faces(size, bold):
    def face(path):
        normal = Path(path)
        heavy = normal.with_name(normal.stem.replace("-Regular", "").removesuffix("-VF") + "-Bold.ttf")
        return ImageFont.truetype(str(heavy if bold and heavy.is_file() else normal), size,
                                  layout_engine=ImageFont.Layout.RAQM)
    return face(find_font()), face(latin_font())


def _runs(line, faces):
    for run in re.findall(r"[\u0b80-\u0bff\u200c\u200d]+|[^\u0b80-\u0bff\u200c\u200d]+", line):
        yield run, faces[0] if "\u0b80" <= run[0] <= "\u0bff" else faces[1]


def _text(draw, text, x, y, width, size, max_lines, color, *, bold=False):
    """Fit whole words, then draw each script with a font that contains it."""
    if os.getenv("CT_V15_VISUAL_PROFILE") == "editorial":
        from ct_v15_visual import faces as font_paths, font_runs, line_width, display
        text = display(text)
        paths = font_paths(bold)
        for pts in range(size, 13, -1):
            lines, current = [], ""
            for word in text.split():
                joined = (current + " " + word).strip()
                if current and line_width(joined, paths, pts) > width:
                    lines.append(current)
                    current = word
                else:
                    current = joined
            if current:
                lines.append(current)
            if lines and len(lines) <= max_lines and all(line_width(line, paths, pts) <= width for line in lines):
                runs = [font_runs(line, paths, pts) for line in lines]
                ascent = max(f.getmetrics()[0] for row in runs for f,v in row)
                descent = max(f.getmetrics()[1] for row in runs for f,v in row)
                advance = ascent+descent+max(2,pts//9)
                for row in runs:
                    left = x
                    for font, value in row:
                        draw.text((left,y+ascent),value,font=font,anchor="ls",fill=color)
                        left += font.getlength(value)
                    y += advance
                return y
        raise ValueError("V15 episode copy cannot fit safe area")
    for pts in range(size, 13, -1):
        faces = _faces(pts, bold)
        def length(value):
            return sum(font.getlength(run) for run, font in _runs(value, faces))
        lines, current = [], ""
        for word in text.split():
            joined = (current + " " + word).strip()
            if current and length(joined) > width:
                lines.append(current)
                current = word
            else:
                current = joined
        if current:
            lines.append(current)
        if len(lines) <= max_lines and all(length(line) <= width for line in lines):
            break
    else:
        raise ValueError("Episode copy does not fit the safe area")
    advance = max(sum(f.getmetrics()) for f in faces) + max(2, pts//9)
    for line in lines:
        left = x
        for run, font in _runs(line, faces):
            draw.text((left, y+pts), run, font=font, anchor="ls", fill=color)
            left += font.getlength(run)
        y += advance
    return y


def overlay(frame, cue, index, series, badge, accent, *, outro=False):
    w, h = frame.size
    portrait = h > w
    left, right = int(w*.075), int(w*(.82 if portrait else .92))
    width = right-left
    base = min(w,h)
    draw = ImageDraw.Draw(frame)
    if index == 0 or outro:
        top = int(h*(.49 if portrait else .43))
        if outro:
            frame = ImageEnhance.Brightness(frame).enhance(.55)
        # A soft shadow leaves the original art visible above the title.
        ramp = Image.linear_gradient("L").resize((1,h-top)).resize((w,h-top))
        shade = Image.new("RGB", (w,h-top), "#071324")
        frame.paste(shade, (0,top), ramp.point(lambda p:min(253,145+2*p)))
        draw = ImageDraw.Draw(frame)
        y = top + int(h*.038)
        draw.rounded_rectangle((left, y, left+max(42,w//11), y+5), radius=2, fill=accent)
        y += int(base*.035)
        if outro:
            y = _text(draw, "முழுத் தொடரையும் படிக்க", left, y, width, int(base*.036), 2, "#F3F4F6")
            y = _text(draw, READ_SITE, left, y, width, int(base*.064), 1, "white", bold=True)
            y += int(base*.043)
            y = _text(draw, "வீடியோவாகப் பார்க்க · ஆடியோவாகக் கேட்க", left, y, width,
                      int(base*.035), 2, "#F3F4F6")
            y = _text(draw, "YouTube", left, y, width, int(base*.040), 1, accent, bold=True)
            _text(draw, CHANNEL, left, y, width, int(base*.049), 1, "white", bold=True)
        else:
            y = _text(draw, badge, left, y, width, int(base*.040), 1, accent, bold=True)
            _text(draw, series, left, y+6, width, int(base*.055), 3, "white", bold=True)
        return frame
    return Image.alpha_composite(frame.convert("RGBA"), subtitle_panel(frame.size, cue)).convert("RGB")


def subtitle_panel(size, cue):
    """Use the same Tamil caption plate over a moving clip or an illustration."""
    w, h = size
    portrait = h > w
    left, right = int(w*.075), int(w*(.82 if portrait else .92))
    base = min(w, h)
    # Measure actual ink, rather than filling a fixed one-third-height box.
    text_layer = Image.new("RGBA", size)
    td = ImageDraw.Draw(text_layer)
    _text(td, cue, left, 12, right-left, int(base*.042), 4, "white", bold=True)
    bbox = text_layer.getbbox()
    if not bbox:
        return text_layer
    cropped = text_layer.crop(bbox)
    bottom = int(h*(.78 if portrait else .89))
    pad = max(8, round(base*.016))
    x = left + (right-left-cropped.width)//2
    y = bottom - cropped.height
    if y < int(h*.45):
        raise ValueError("Subtitle exceeds mobile-safe region")
    panel = Image.new("RGBA", size)
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle((x-pad, y-pad, x+cropped.width+pad, bottom+pad),
                         radius=pad, fill=(7,18,33,184))
    panel.alpha_composite(cropped, (x,y))
    return panel
