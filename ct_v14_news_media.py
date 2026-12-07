"""Create an original, attributed vertical news bulletin from an official feed entry."""
from datetime import datetime
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import wave
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw
from poster_generator import find_font, font_at, latin_font, require_tamil_shaping
from v12_voice import synthesize

BEATS = {"anime": ("அனிமே", "AnimeNews"), "donghua": ("டோங்ஹுவா", "DonghuaNews"),
         "animation": ("அனிமேஷன்", "AnimationNews")}


def bulletin_text(item):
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
    caption = (f"{beat} செய்தி · {label}\n{headline}\n\n"
               f"அதிகாரப்பூர்வ மூலம் · {item['source']}\n{item['source_link']}\n\n"
               f"#CartoonTamilan #{tag} #தமிழ்")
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


def _card(item, target):
    require_tamil_shaping()
    beat, label, _ = bulletin_text(item)
    image = Image.new("RGB", (720, 1280))
    draw = ImageDraw.Draw(image)
    for y in range(image.height):
        a = y / image.height
        draw.line((0, y, 720, y), fill=(int(18 + 20*a), int(24 + 13*a), int(55 + 19*a)))
    accent, white, soft = "#81EFE0", "#FFFCF5", "#C5CCDE"
    tamil, latin = find_font(), latin_font()
    draw.rectangle((48, 118, 56, 163), fill=accent)
    draw.text((73, 122), "CARTOON TAMILAN", font=font_at(latin, 29), fill=white)
    draw.text((49, 228), beat + " செய்தி", font=font_at(tamil, 36), fill=accent)
    draw.text((49, 295), label, font=font_at(tamil, 29), fill=soft)
    draw.line((50, 378, 661, 378), fill="#56617B", width=2)
    title = item["headline"]
    face = latin
    if re.search(r"[\u3000-\u30ff\u3400-\u9fff]", title):
        face = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
    elif re.search(r"[\u0b80-\u0bff]", title):
        face = tamil
    elif re.search(r"[\u0900-\u097f]", title):
        face = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf"
    for size in range(54, 25, -2):
        font = font_at(face, size)
        lines = _headline_lines(draw, title, font, 605)
        height = int(size * 1.52)
        if height * len(lines) <= 457:
            break
    for index, line in enumerate(lines):
        draw.text((49, 409 + index * height), line, font=font, fill=white)
    draw.line((50, 909, 661, 909), fill="#56617B", width=2)
    draw.text((49, 937), "அதிகாரப்பூர்வ மூலம்", font=font_at(tamil, 24), fill=accent)
    draw.text((49, 991), item["source"], font=font_at(latin, 29), fill=white)
    stamp = datetime.fromisoformat(item["published_at"]).astimezone(ZoneInfo("Asia/Kolkata"))
    draw.text((50, 1055), stamp.strftime("%d %b %Y  ·  %H:%M IST"), font=font_at(latin, 21), fill=soft)
    draw.text((50, 1121), "cartoontamilan.in", font=font_at(latin, 22), fill=accent)
    image.save(target)


def _narration(item, work):
    beat, label, _ = bulletin_text(item)
    headline = item["headline"]
    lang = "en"
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", headline):
        lang = "cmn" if item["category"] == "donghua" else "ja"
    elif re.search(r"[\u0b80-\u0bff]", headline):
        lang = "ta"
    elif re.search(r"[\u0900-\u097f]", headline):
        lang = "hi"
    parts = [(f"கார்ட்டூன் தமிழன் {beat} செய்திகள். {label}.", "ta"),
             (f"From {item['source']}.", "en"), (headline + ".", lang),
             ("அதிகாரப்பூர்வ அறிவிப்பிற்கான இணைப்பு இந்தப் பதிவில் உள்ளது.", "ta")]
    frames = []
    for i, (text, voice) in enumerate(parts):
        clip = work / f"voice-{i}.wav"
        synthesize(text, clip, lang=voice, rights_confirmed=True)
        with wave.open(str(clip), "rb") as source:
            if i == 0:
                params = source.getparams()
            if source.getparams()[:3] != params[:3]:
                raise ValueError("Unexpected format from local news voice")
            frames.append(source.readframes(source.getnframes()))
    output = work / "bulletin.wav"
    pause = bytes(params.sampwidth * params.nchannels * int(params.framerate * 0.23))
    audio = pause.join(frames)
    with wave.open(str(output), "wb") as dest:
        dest.setparams(params)
        dest.writeframes(audio)
    return output, len(audio) / (params.framerate * params.sampwidth * params.nchannels)


def render_bulletin(item, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "bulletin.mp4"
    if target.is_file():
        return target
    with TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        card = work / "headline.png"
        _card(item, card)
        audio, seconds = _narration(item, work)
        video = work / "bulletin.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-loop", "1", "-framerate", "24",
                        "-i", str(card), "-i", str(audio), "-af", "apad", "-t", f"{max(8, seconds+1.1):.3f}",
                        "-c:v", "libx264", "-tune", "stillimage", "-preset", "veryfast", "-threads", "2",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-b:a", "128k",
                        "-movflags", "+faststart", str(video)], check=True, timeout=180, capture_output=True)
        from ct_v14_video_publish import _require_audio
        _require_audio(video)
        video.replace(target)
    return target
