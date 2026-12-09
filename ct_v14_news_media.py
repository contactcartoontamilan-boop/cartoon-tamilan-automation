"""Render a vertical news Reel with the source picture and an original instrumental."""
from datetime import datetime
from pathlib import Path
import fcntl
import hashlib
import json
import os
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from poster_generator import find_font, font_at, latin_font, require_tamil_shaping
from ct_v14_news_music import make_music
from ct_v14_news_photos import source_photo

EDITORIAL = os.getenv("CT_V15_VISUAL_PROFILE") == "editorial"
MOTION = os.getenv("CT_V15_NEWS_MOTION", "").lower() == "true"
TAMIL_NEWS = MOTION and os.getenv("CT_V15_TAMIL_NEWS", "").lower() == "true"
FORMAT = "source-motion-tamil-official-v22" if TAMIL_NEWS else "source-motion-four-v15" if MOTION else "source-photo-editorial-v15" if EDITORIAL else "source-photo-instrumental-v1"

BEATS = {"anime": ("அனிமே", "AnimeNews"), "donghua": ("டோங்ஹுவா", "DonghuaNews"),
         "animation": ("அனிமேஷன்", "AnimationNews")}


def bulletin_text(item, *, photo_credit=""):
    headline = item["headline"]
    if re.search(r"\btrailer\b|予告|预告|預告", headline, re.I):
        label = "டிரெய்லர்"
    elif re.search(r"\bteaser\b|特報", headline, re.I):
        label = "டீசர்"
    elif re.search(r"\bdub(?:bed|bing)?\b", headline, re.I):
        label = "டப்பிங் செய்தி"
    elif item["studio_video"]:
        label = "புதிய வீடியோ"
    else:
        label = "புதிய அறிவிப்பு"
    beat, tag = BEATS.get(item["category"], BEATS["animation"])
    credit_line = f"படம் · {photo_credit}\n" if photo_credit else ""
    caption = (f"{beat} செய்தி · {label}\n{headline}\n\n"
               f"அதிகாரப்பூர்வ மூலம் · {item['source']}\n{credit_line}{item['source_link']}\n\n"
               f"#CartoonTamilan #{tag} #தமிழ் #TamilAnimeNews" if item["category"] == "anime" else
               f"{beat} செய்தி · {label}\n{headline}\n\n"
               f"அதிகாரப்பூர்வ மூலம் · {item['source']}\n{credit_line}{item['source_link']}\n\n"
               f"#CartoonTamilan #{tag} #தமிழ்")
    if TAMIL_NEWS:
        from ct_v15_tamil_news import script
        news = script(item)
        caption = "\n\n".join([news["heading"], *news["facts"], "அதிகாரப்பூர்வ மூலம்: "+news["source"], credit_line+news["source_link"], "மேலும் செய்திகளுக்கு CartoonTamilan.in", "#CartoonTamilan #TamilNews #"+tag+" #தமிழ்"])
    return beat, label, caption


def _headline_lines(draw, text, font, width):
    lines, line = [], ""
    # A Japanese headline may not contain spaces at all.
    for token in re.findall(r"[\u3000-\u30ff\u3400-\u9fff]|[^\s\u3000-\u30ff\u3400-\u9fff]+|\s+", text):
        if line and draw.textlength((line + token).rstrip(), font=font) > width:
            lines.append(line.rstrip())
            line = ""
        for char in token:
            if not line and char.isspace():
                continue
            if line and draw.textlength(line + char, font=font) > width:
                lines.append(line.rstrip())
                line = ""
            line += char
    return [s for s in [*lines, line.rstrip()] if s]


def _card(item, photo, target):
    require_tamil_shaping()
    beat, label, _ = bulletin_text(item)
    if EDITORIAL:
        from ct_v15_visual import render_artwork
        from ct_v15_editorial import fit
        title = fit(item["headline"], 100)
        if not title:
            raise ValueError("News headline needs editorial review")
        render_artwork(photo, title, target, (1080,1920), hint="news",
                       label=beat + " / " + label,
                       footer=str(item["source"]) + " / CartoonTamilan.in",
                       news=True)
        return
    image = Image.new("RGB", (720, 1280), "#0C1420")
    hero = (720, 634)
    backdrop = ImageOps.fit(photo, hero, method=Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(27))
    image.paste(ImageEnhance.Brightness(backdrop).enhance(0.46), (0, 113))
    sharp = ImageOps.contain(photo, hero, method=Image.Resampling.LANCZOS)
    image.paste(sharp, ((720-sharp.width)//2, 113+(hero[1]-sharp.height)//2))
    draw = ImageDraw.Draw(image)
    white, accent, soft = "#FAF9F4", "#8DE7DE", "#B7C6D1"
    tamil, latin = find_font(), latin_font()
    draw.text((41, 49), "CARTOON TAMILAN", font=font_at(latin, 26), fill=white)
    draw.rectangle((0, 747, 720, 752), fill=accent)
    draw.text((42, 775), beat + " செய்தி  ·  " + label, font=font_at(tamil, 23), fill=accent)
    title = item["headline"]
    face = latin
    if re.search(r"[\u3000-\u30ff\u3400-\u9fff]", title):
        face = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    elif re.search(r"[\u0b80-\u0bff]", title):
        face = tamil
    elif re.search(r"[\u0900-\u097f]", title):
        face = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf"
    for size in range(47, 20, -2):
        font = font_at(face, size)
        lines = _headline_lines(draw, title, font, 625)
        height = round(size * 1.38)
        if len(lines) * height <= 242:
            break
    for i, line in enumerate(lines):
        draw.text((42, 827 + i*height), line, font=font, fill=white)
    draw.line((42, 1102, 678, 1102), fill="#384451", width=2)
    draw.text((42, 1122), item["source"], font=font_at(latin, 25), fill=white)
    stamp = datetime.fromisoformat(item["published_at"]).astimezone(ZoneInfo("Asia/Kolkata"))
    draw.text((42, 1173), stamp.strftime("%d %b %Y  ·  %H:%M IST"), font=font_at(latin, 19), fill=soft)
    image.save(target, format="JPEG", quality=94, subsampling=0)


def render_bulletin(item, folder):
    item = dict(item)
    from ct_v22_official_visuals import synthetic_item, cached_official
    if not synthetic_item(item) and not TAMIL_NEWS:
        from ct_v14_news_photos import SourcePhotoUnavailable
        raise SourcePhotoUnavailable("Tamil official-visual renderer required")
    if TAMIL_NEWS:
        from ct_v15_tamil_news import script
        item["tamil_script"] = script(item)
    folder = Path(folder) / FORMAT
    folder.mkdir(parents=True, exist_ok=True)
    movie = folder / "bulletin.mp4"
    cover = folder / "cover.jpg"
    manifest = folder / "media.json"
    with (folder / ".render.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if movie.is_file() and cover.is_file() and manifest.is_file():
            try:
                cached = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = {}
            if (isinstance(cached, dict) and cached.get("format") == FORMAT
                    and cached.get("source_link") == item["source_link"]
                    and (not TAMIL_NEWS or cached.get("headline") == item["headline"])
                    and cached_official(item,cached)
                    and movie.stat().st_size > 0 and cover.stat().st_size > 0):
                return movie
        supplied = item.get("photo_candidates") or []
        if isinstance(supplied, str):
            supplied = json.loads(supplied)
        if MOTION:
            from ct_v15_news_motion import permitted_photos, official_plan
            photos = permitted_photos(item, supplied)
            if photos:
                source=official_plan(photos)[0][1]
            else:
                source={"origin":"synthetic_test_graphic","url":"","credit":""}
        else:
            photo, source = source_photo(item, supplied)
        with TemporaryDirectory(dir=folder) as tmp:
            work = Path(tmp)
            if not MOTION:
                _card(item, photo, work/"cover.jpg")
            mood, seconds = make_music(item, work/"instrumental.wav")
            music_proof = {"kind":"original_synthesis","mood":mood}
            if MOTION:
                from ct_v15_music_library import family, select_track
                candidate = work/"licensed.wav"
                proof = select_track(mood,family(item["headline"]+" "+item["source"]),seconds,candidate,item["source_link"])
                if proof:
                    candidate.replace(work/"instrumental.wav")
                    music_proof = proof
            boundaries = None
            if TAMIL_NEWS:
                if os.getenv("CT_V14_REEL_VOICE", "indic_tiny").strip().lower() != "indic_tiny":
                    raise ValueError("Narrated news requires local Tamil neural voice")
                from ct_v14_hourly_media import _voice_timeline
                _, boundaries = _voice_timeline(item["tamil_script"]["cues"], 90, work, work, short=False)
                seconds = boundaries[-1]/24
                if not 8 <= seconds <= 90:
                    raise ValueError("Narrated news duration outside 8–90 seconds")
            target = work/"bulletin.mp4"
            if MOTION:
                from ct_v15_news_motion import motion_bulletin
                beat, label, _ = bulletin_text(item)
                provenance = motion_bulletin(dict(item,motion_beat=beat,motion_label=label),photos,work,seconds,narration_boundaries=boundaries)
            else:
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-loop", "1", "-framerate", "24",
                            "-i", str(work/"cover.jpg"), "-i", str(work/"instrumental.wav"),
                            "-map", "0:v:0", "-map", "1:a:0", "-t", f"{seconds:.3f}",
                            "-c:v", "libx264", "-tune", "stillimage", "-preset", "veryfast", "-threads", "2",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k",
                            "-movflags", "+faststart", str(target)], check=True, timeout=180, capture_output=True)
            from ct_v14_video_publish import _require_audio
            _require_audio(target)
            url = urlsplit(source["url"])
            record = {"format": FORMAT, "source_link": item["source_link"], "photo_origin": source["origin"],
                      "photo_url": url._replace(query="",fragment="").geturl(), "photo_host": url.hostname,
                      "photo_credit": source.get("credit") or item["source"], "audio": "instrumental_only",
                      "music_mood": mood, "seconds": round(seconds,2),
                      "cover_sha256": hashlib.sha256((work/"cover.jpg").read_bytes()).hexdigest()}
            if TAMIL_NEWS:
                record.update(audio="tamil_narration_with_music",headline=item["headline"],tamil_script=item["tamil_script"],narration_boundaries=boundaries)
            if MOTION:
                record.update(slides=provenance,slide_count=4,licensed_photo_count=len(photos),motion_text=True,music_provenance=music_proof)
                if not photos:
                    record["photo_credit"] = ""
                if not cached_official(item,record):
                    raise ValueError("Official source visual provenance validation failed")
            (work/"media.json").write_text(json.dumps(record, ensure_ascii=False)+"\n", encoding="utf-8")
            (work/"cover.jpg").replace(cover)
            target.replace(movie)
            (work/"media.json").replace(manifest)
    return movie
