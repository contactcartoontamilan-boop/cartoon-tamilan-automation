"""Optional media stage for the hourly original-story queue.

It creates title-inspired draft media only; generated assets require review.
The verified queue carries these assets to the per-platform publishers.
"""
from __future__ import annotations

import math
import wave
import hashlib
import json
import os
import re
import tempfile
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ct_multimedia import generate_image, generate_video, generate_voice
from ctos.creative import render_pack
from ctos.platforms import PLATFORM_IMAGE
from ctos.qa import validate_assets
from v12_story_reader import owned_story_url


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("." + path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    temp.replace(path)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _enabled() -> bool:
    hourly = os.getenv("CT_V14_HOURLY_MEDIA_ENABLED", "false").lower() == "true"
    api_mode = os.getenv("ENABLE_AI_MEDIA_API", "false").lower() == "true"
    local_video = os.getenv("CT_V14_LOCAL_VIDEO_ENABLED", "false").lower() == "true"
    return hourly and (api_mode or local_video)


def _mux_voice(video: Path, voice: Path, output: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg unavailable; keep separate video and voice assets")
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(video), "-i", str(voice),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
        "-shortest", "-movflags", "+faststart", str(output),
    ]
    result = subprocess.run(command, capture_output=True, text=True,
                            timeout=180, check=False)
    if result.returncode or not output.is_file() or output.stat().st_size < 1024:
        output.unlink(missing_ok=True)
        raise RuntimeError("Could not combine short video and voice track")
    return output




def _scene_picture(index, passage, cover, scene_dir, destination, used,
                   dimensions=(720, 1280)):
    """Use numbered episode artwork, then original local interlude illustrations."""
    from PIL import Image, ImageOps

    candidates = [scene_dir / f"scene_{index + 1:02d}.{ext}"
                  for ext in ("png", "jpg", "jpeg", "webp")]
    if index == 0:
        candidates.append(cover)
    for path in candidates:
        if not path.is_file():
            continue
        with Image.open(path) as source:
            picture = ImageOps.contain(source.convert("RGB"), dimensions)
        digest = hashlib.sha256(picture.tobytes()).digest()
        if digest not in used:
            used.add(digest)
            canvas = Image.new("RGB", dimensions, "#101827")
            canvas.paste(
                picture,
                ((dimensions[0] - picture.width) // 2,
                 (dimensions[1] - picture.height) // 2),
            )
            canvas.save(destination)
            return
    # Keep the episode's visual identity when numbered scene illustrations are missing.
    # Alternate framing on its own artwork; never illustrate invented events.
    with Image.open(cover) as original:
        source = original.convert("RGB")
    anchors = ((0.5, 0.5), (0.25, 0.42), (0.75, 0.45), (0.5, 0.62))
    canvas = ImageOps.fit(source, dimensions, centering=anchors[index % len(anchors)])
    canvas.save(destination)



def _speak_mixed_tamil(neural, spoken, path):
    """Keep Tamil on the configured model and read embedded English terms locally."""
    spoken = spoken.replace("CartoonTamilan Official YouTube Channel", "கார்ட்டூன் தமிழன் யூடியூப் சேனல்")
    spoken = spoken.replace("CartoonTamilan.in", "கார்ட்டூன் தமிழன் டாட் இன்")
    latin = r"[A-Za-z]+(?:[ .'-]+[A-Za-z]+)*"
    if not re.search(latin, spoken):
        neural.save_wav(neural.synthesize(spoken, voice="female", seed=0), str(path))
        return
    with wave.open(str(path), "wb") as result:
        result.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        for index, part in enumerate(re.split("(" + latin + ")", spoken)):
            if not any(ch.isalnum() for ch in part):
                continue
            clip = path.with_name(f"{path.stem}_part{index}.wav")
            if re.fullmatch(latin, part):
                raw = clip.with_suffix(".raw.wav")
                subprocess.run(["espeak-ng", "-v", "en-us+f3", "-s", "150", "-w", str(raw), "--stdin"],
                               input=part, text=True, check=True, timeout=45)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(raw), "-ar", "24000",
                                "-ac", "1", "-c:a", "pcm_s16le", str(clip)], check=True, timeout=45)
            else:
                neural.save_wav(neural.synthesize(part, voice="female", seed=0), str(clip))
            with wave.open(str(clip), "rb") as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 24000):
                    raise ValueError("Mixed narration requires mono 24 kHz PCM")
                result.writeframesraw(audio.readframes(audio.getnframes()))


def _voice_timeline(cues, seconds, work, scene_dir, *, short=False):
    """Pad each spoken line to its scene boundary on the 24 fps timeline."""
    from v12_voice import synthesize

    provider = os.getenv("CT_V14_REEL_VOICE", "indic_tiny").strip().lower()
    if provider not in {"espeak", "recorded", "azure", "indic_tiny"}:
        raise ValueError("Expected CT_V14_REEL_VOICE=espeak, recorded, azure or indic_tiny")
    rate_target = "24000" if provider == "azure" else "22050"
    neural = None
    if provider == "indic_tiny":
        import sys
        configured_model_dir = os.getenv("CT_TAMIL_MODEL_DIR", "").strip()
        if configured_model_dir:
            model_dir = Path(configured_model_dir).expanduser().resolve(strict=True)
        else:
            # Free, pinned Tamil female TTS model; Hugging Face caches it for later runs.
            from huggingface_hub import HfApi, snapshot_download
            model_repo = "sulabhkatiyar/indic-tiny-tts-tamil"
            model_revision = HfApi().model_info(model_repo, revision="c3a32ec").sha
            model_dir = Path(snapshot_download(
                repo_id=model_repo, revision=model_revision,
                ignore_patterns=["*.safetensors", "samples/*", "assets/*"],
            )).resolve(strict=True)
        if str(model_dir) not in sys.path:
            sys.path.insert(0, str(model_dir))
        from indic_tiny_tts import TinyTTSOnnx
        neural = TinyTTSOnnx.from_pretrained(str(model_dir))
        rate_target = "24000"
    def make_clip(index):
        spoken = cues[index].replace(" · ", ". ")
        # An episode editor can supply a recorded reading for this exact cue.
        path = scene_dir / f"voice_{index+1:02d}.wav"
        transcript = path.with_suffix(".txt")
        if path.is_file() and transcript.is_file() and transcript.read_text(encoding="utf-8").strip() == spoken:
            converted = work / f"line_{index}.wav"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                            "-ar", rate_target, "-ac", "1", "-c:a", "pcm_s16le", str(converted)],
                           check=True, timeout=120)
            path = converted
        elif provider == "recorded":
            raise ValueError(f"Missing matching Tamil recording for scene {index + 1}")
        elif neural is not None:
            path = work / f"line_{index}.wav"
            _speak_mixed_tamil(neural, spoken, path)
        elif provider == "azure":
            from ctos.v14_voice import azure_tamil_female
            path = azure_tamil_female(spoken, work / f"line_{index}.wav",
                                      rights_confirmed=True)
        else:
            path = synthesize(spoken, work / f"line_{index}.wav", lang="ta",
                              rights_confirmed=True)
        if provider == "indic_tiny":
            speed = float(os.getenv("CT_TAMIL_VOICE_SPEED", "1.3"))
            if not 1.3 <= speed <= 1.5:
                raise ValueError("CT_TAMIL_VOICE_SPEED must be between 1.3 and 1.5")
            faster = work / f"tempo_{index}.wav"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
                            "-af", f"atempo={speed}", str(faster)], check=True, timeout=120)
            path = faster
        with wave.open(str(path), "rb") as clip:
            if clip.getnchannels() != 1 or clip.getsampwidth() != 2:
                raise ValueError("Expected mono 16-bit narration")
            rate, count = clip.getframerate(), clip.getnframes()
            return rate, max(60, math.ceil(24 * count / rate) + 10), clip.readframes(count)

    selected, boundaries = [], [0]
    outro = make_clip(len(cues) - 1) if short else None
    with wave.open(str(work / "narration.wav"), "wb") as track:
        def append_clip(caption, clip):
            rate, frames, samples = clip
            if not selected:
                track.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            elif rate != track.getframerate():
                raise ValueError("Narration sample rate changed")
            end = boundaries[-1] + frames
            length = end * rate // 24 - boundaries[-1] * rate // 24
            track.writeframesraw(samples + bytes(2 * length - len(samples)))
            boundaries.append(end)
            selected.append(caption)

        for index, caption in enumerate(cues[:-1] if short else cues):
            if short and selected and boundaries[-1] + outro[1] >= seconds * 24:
                break
            clip = make_clip(index)
            if short and boundaries[-1] + clip[1] + outro[1] > 180 * 24:
                if not selected:
                    raise ValueError("Opening narration exceeds Reel duration limit")
                break
            append_clip(caption, clip)
        if short:
            append_clip(cues[-1], outro)
    return selected, boundaries


def _split_cues(text: str, limit: int = 150) -> list[str]:
    """Split source text into short Tamil-readable narration/subtitle units."""
    source = re.sub(r"\s+", " ", str(text or "")).strip()
    if not source:
        return []
    sentences = re.split(r"(?<=[.!?…।])\s+", source)
    cues, current = [], ""
    for sentence in sentences:
        sentence = sentence.strip()
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit + 1)
            if cut < limit // 2:
                cut = limit
            part, sentence = sentence[:cut].strip(), sentence[cut:].strip()
            if current:
                cues.append(current)
                current = ""
            if part:
                cues.append(part)
        if not sentence:
            continue
        candidate = (current + " " + sentence).strip()
        if len(candidate) > limit and current:
            cues.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        cues.append(current)
    return cues


def _chapter_text(url: str) -> str:
    """Retrieve only an owned public chapter; return the source text without rewriting."""
    from v12_story_reader import _get_html, extract_chapter_text
    if not owned_story_url(url):
        raise ValueError("Full episode narration requires an owned HTTPS chapter URL")
    session = requests.Session()
    session.headers.update({"User-Agent": "CartoonTamilanEpisodeRenderer/1.0"})
    text = extract_chapter_text(_get_html(url, session), limit_chars=1000000)
    if len(text) < 120:
        raise ValueError("Could not extract readable chapter text from the owned story page")
    return text


def _create_reel_sound_design(music_path: Path, effects_path: Path,
                               boundaries: list[int], cues: list[str],
                               rate: int = 24000) -> None:
    """Create separate original music and scene-synced effect tracks."""
    import random
    import struct

    frames = max(1, round(boundaries[-1] * rate / 24))
    effects = [0.0] * frames
    rng = random.Random(4217)
    effect_frames = max(1, int(rate * 0.48))
    magic_words = ("மாய", "சக்தி", "மந்திர", "ஒளி", "magic", "power")
    action_words = ("போர்", "தாக்கு", "வாள்", "அடி", "சண்டை", "fight", "attack")
    suspense_words = ("ரகசிய", "இருள்", "மர்ம", "shadow", "secret")

    for scene_index, boundary in enumerate(boundaries[1:-1], start=1):
        cue = cues[min(scene_index, len(cues) - 1)].lower()
        start = round(boundary * rate / 24)
        end = min(frames, start + effect_frames)
        kind = ("magic" if any(word in cue for word in magic_words) else
                "action" if any(word in cue for word in action_words) else
                "suspense" if any(word in cue for word in suspense_words) else
                "whoosh")
        for sample_index in range(start, end):
            pos = sample_index - start
            phase = pos / effect_frames
            envelope = math.sin(math.pi * phase) ** 1.5
            noise = rng.uniform(-1.0, 1.0)
            sweep = math.sin(2 * math.pi * (360 + 680 * phase) * pos / rate)
            thump = math.sin(2 * math.pi * (92 - 42 * phase) * pos / rate)
            if kind == "magic":
                effect = 0.10 * sweep + 0.035 * noise
            elif kind == "action":
                effect = 0.18 * thump + 0.055 * noise
            elif kind == "suspense":
                effect = 0.12 * thump + 0.025 * noise
            else:
                effect = 0.15 * noise + 0.035 * thump
            effects[sample_index] += envelope * effect

    def write_mono(path: Path, values) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            block = bytearray()
            for value in values:
                sample = max(-0.95, min(0.95, value))
                block.extend(struct.pack("<h", int(sample * 32767)))
                if len(block) >= 65536:
                    out.writeframesraw(block)
                    block.clear()
            if block:
                out.writeframesraw(block)

    def music_samples():
        chords = (
            (110.00, 130.81, 164.81),
            (98.00, 123.47, 146.83),
            (82.41, 110.00, 130.81),
            (98.00, 130.81, 164.81),
        )
        for index in range(frames):
            t = index / rate
            chord_position = t / 8.0
            chord_index = int(chord_position) % len(chords)
            blend = min(1.0, max(0.0, (chord_position % 1.0 - 0.82) / 0.18))
            current, following = chords[chord_index], chords[(chord_index + 1) % len(chords)]
            pad = sum(math.sin(2 * math.pi * frequency * t)
                      for frequency in current) / 3
            next_pad = sum(math.sin(2 * math.pi * frequency * t)
                           for frequency in following) / 3
            pulse_phase = t % 1.6
            pulse = max(0.0, 1.0 - pulse_phase / 0.30)
            yield 0.085 * ((1.0 - blend) * pad + blend * next_pad) + (
                0.018 * pulse * math.sin(2 * math.pi * 55.0 * t)
            )

    write_mono(music_path, music_samples())
    write_mono(effects_path, effects)




def _episode_reel(story: dict, artwork: Path, folder: Path, seconds: int,
                  scene_dir: Path, *, narration_text: str | None = None,
                  output_name: str = "teaser.mp4", is_full_episode: bool = False,
                  output_size: tuple[int, int] | None = None) -> Path:
    """Render a source-faithful episode video in a requested social aspect ratio."""
    from poster_generator import find_font, lines_for, require_tamil_shaping
    from PIL import Image, ImageDraw, ImageFont
    require_tamil_shaping()

    title = " ".join(story["title"].split())
    number = story.get("episode_number")
    if not number:
        match = re.search(
            r"(?i)(?:episode|ep|part|எபிசோடு|பகுதி)[\s._:-]*(\d+)", title
        )
        if match:
            number = match.group(1)
    label = f"எபிசோடு {number}" if number else "தமிழ்க் கதை"
    opening = title if len(title) <= 70 else label
    series_source = str(
        story.get("series_title") or story.get("series_name") or story.get("series")
        or story.get("slug") or story.get("link") or title
    ).strip()
    if "://" in series_source:
        series_source = series_source.rstrip("/").rsplit("/", 1)[-1]
    series_name = re.sub(
        r"(?i)(?:[-_ ]+(?:episode|ep|part|எபிசோடு|பகுதி)[-_ ]*\d+.*)$", "",
        series_source,
    ).replace("-", " ").replace("_", " ").strip() or title
    series_name = " ".join(series_name.split())
    palettes = (
        ("#102A43", "#65D6C4"),
        ("#2C1E4A", "#C6A8FF"),
        ("#45202A", "#FFB86B"),
        ("#163B5C", "#7DD3FC"),
        ("#34351D", "#E9D66B"),
    )
    series_digest = hashlib.sha256(series_name.casefold().encode("utf-8")).digest()
    series_color, series_accent = palettes[series_digest[0] % len(palettes)]
    episode_badge = label
    source_text = str(narration_text or story.get("summary") or "").strip()
    if not source_text:
        raise ValueError("No story text available for voice-over")
    body_cues = _split_cues(source_text, 150)
    if is_full_episode:
        cues = [opening, *body_cues]
    else:
        cues = [
            opening, *body_cues,
            "முழுக் கதையைப் படிக்க: CartoonTamilan.in\n"
            "முழு வீடியோ: CartoonTamilan Official YouTube Channel",
        ]

    folder.mkdir(parents=True, exist_ok=True)
    frame_width, frame_height = output_size or (
        (1280, 720) if is_full_episode else (720, 1280)
    )
    frame_size = (frame_width, frame_height)
    frames = seconds * 24
    font = Path(find_font()).resolve()

    with tempfile.TemporaryDirectory(dir=folder) as temp:
        work = Path(temp)

        voiced = os.getenv("CT_V14_LOCAL_VOICE_ENABLED", "true").lower() == "true"
        if voiced:
            cues, boundaries = _voice_timeline(cues, seconds, work, scene_dir, short=not is_full_episode)
        else:
            if not is_full_episode:
                cues = [cues[0], *cues[1:-1][:max(1, seconds // 6)], cues[-1]]
            boundaries = [frames * i // len(cues) for i in range(len(cues) + 1)]
        actual_seconds = boundaries[-1] / 24
        if voiced and not is_full_episode and not 60 <= actual_seconds <= 180:
            raise ValueError(
                f"Reel voice duration {actual_seconds:.1f}s is outside the requested 60–180s range"
            )
        def stamp(ms):
            return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
        blocks = []
        for index, line in enumerate(cues):
            # SRT is interpreted by libass. Keep chapter content as plain text.
            line = re.sub(r"[<>{}\\]", "", line)
            start = stamp(round(boundaries[index] * 1000 / 24))
            end = stamp(round(boundaries[index + 1] * 1000 / 24))
            blocks.append(f"{index + 1}\n{start} --> {end}\n{line}\n")
        subtitles = work / "subtitles.srt"
        subtitles.write_text("\n".join(blocks), encoding="utf-8")
        inputs, filters, used = [], [], set()
        for index, cue in enumerate(cues):
            image = work / f"shot_{index}.png"
            _scene_picture(index, cue, artwork, scene_dir, image, used, frame_size)
            with Image.open(image) as source:
                frame = source.convert("RGB")
            draw = ImageDraw.Draw(frame)
            if index == 0:
                # Keep the artwork visible; give every series a consistent accent
                # and identify this episode with a small opening badge.
                draw.rounded_rectangle(
                    (38, 28, frame_width - 38, 104), radius=18, fill=series_color
                )
                draw.rounded_rectangle(
                    (38, 28, 51, 104), radius=6, fill=series_accent
                )
                badge_text = f"{series_name[:34]}  ·  {episode_badge}"
                badge_font = None
                for badge_size in range(25, 15, -1):
                    candidate_font = ImageFont.truetype(
                        str(font), badge_size, layout_engine=ImageFont.Layout.RAQM
                    )
                    if draw.textbbox((0, 0), badge_text, font=candidate_font)[2] <= frame_width - 130:
                        badge_font = candidate_font
                        break
                if badge_font is None:
                    badge_text = f"{series_name[:22]}  ·  {episode_badge}"
                    badge_font = ImageFont.truetype(
                        str(font), 16, layout_engine=ImageFont.Layout.RAQM
                    )
                draw.text((70, 66), badge_text, font=badge_font,
                          anchor="lm", fill="white")
            display_caption = " ".join(
                part.strip() for part in cue.splitlines() if part.strip()
            )
            display_caption = re.sub(r"\\s+", " ", display_caption).strip()
            cta_card = not is_full_episode and index == len(cues) - 1
            max_caption_lines = 3 if cta_card else 2
            font_sizes = range(34, 19, -2) if cta_card else range(38, 23, -2)
            for size in font_sizes:
                face = ImageFont.truetype(str(font), size, layout_engine=ImageFont.Layout.RAQM)
                try:
                    lines = lines_for(draw, display_caption, face, frame_width - 110)
                except ValueError:
                    continue
                if len(lines) <= max_caption_lines:
                    break
            if len(lines) > max_caption_lines:
                lines = lines[:max_caption_lines]
                lines[-1] = lines[-1].rstrip(" ,;:.") + "…"
            step = sum(face.getmetrics()) + 2
            box_bottom = frame_height - 36
            box_height = step * len(lines) + 24
            box_top = max(12, box_bottom - box_height)
            draw.rounded_rectangle((38, box_top, frame_width-38, box_bottom),
                                   radius=16, fill="#101827")
            top = box_top + 12
            for line in lines:
                draw.text((frame_width // 2, top), line, font=face,
                          anchor="ma", fill="white")
                top += step
            frame.save(image)
            inputs.extend(["-i", image.name])
            shot_frames = boundaries[index + 1] - boundaries[index]
            filters.append(
                f"[{index}:v]zoompan=z='1+0.04*on/{shot_frames}':"
                f"x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d={shot_frames}:"
                f"s={frame_width}x{frame_height}:fps=24,setsar=1,format=yuv420p[s{index}]"
            )
        sequence = "".join(f"[s{i}]" for i in range(len(cues)))
        filters.append(sequence + f"concat=n={len(cues)}:v=1:a=0[out]")
        audio = ["-an"]
        sound_design_enabled = (
            not is_full_episode
            and os.getenv("CT_V14_REEL_SOUND_DESIGN_ENABLED", "true").lower() == "true"
        )
        music_path = work / "music_bed.wav"
        effects_path = work / "scene_effects.wav"
        if sound_design_enabled:
            _create_reel_sound_design(music_path, effects_path, boundaries, cues)
        if voiced:
            inputs.extend(["-i", "narration.wav"])
            voice_index = len(cues)
            if sound_design_enabled:
                inputs.extend(["-i", music_path.name, "-i", effects_path.name])
                music_index = voice_index + 1
                effects_index = voice_index + 2
                filters.append(
                    f"[{voice_index}:a]highpass=f=65,"
                    "loudnorm=I=-17:TP=-1.5:LRA=8,"
                    "pan=stereo|c0=c0|c1=c0[voice_src];"
                    "[voice_src]asplit=2[voice_sc][voice_mix];"
                    f"[{music_index}:a]volume=1.5,pan=stereo|c0=c0|c1=c0[music];"
                    "[music][voice_sc]sidechaincompress=threshold=0.04:ratio=3:"
                    "attack=30:release=650[ducked_music];"
                    f"[{effects_index}:a]volume=1.0,pan=stereo|c0=c0|c1=c0[sfx];"
                    "[ducked_music][sfx]amix=inputs=2:duration=first:weights='1 1'[bed_sfx];"
                    "[bed_sfx][voice_mix]amix=inputs=2:duration=first:weights='1 1',"
                    "loudnorm=I=-16:TP=-1.5:LRA=8[aout]"
                )
                audio = ["-map", "[aout]", "-ar", "48000",
                         "-c:a", "aac", "-b:a", "160k"]
            else:
                audio = [
                    "-map", f"{voice_index}:a:0",
                    "-af", "highpass=f=65,loudnorm=I=-17:TP=-1.5:LRA=8",
                    "-ar", "48000", "-c:a", "aac", "-b:a", "128k",
                ]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *inputs,
                        "-filter_complex_threads", "1", "-filter_complex", ";".join(filters),
                        "-map", "[out]", *audio,
                        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", output_name], cwd=work,
                       check=True, timeout=max(300, math.ceil(actual_seconds * 6)))
        if voiced:
            (work / "narration.wav").replace(folder / "narration.wav")
        subtitles.replace(folder / "subtitles.srt")
        (work / output_name).replace(folder / output_name)
    return folder / output_name


def _first_episode_for_story(story: dict) -> dict | None:
    """Find episode 1 for this series in the incremental episode catalog."""
    link = str(story.get("link") or "").strip()
    parent_url = str(story.get("parent_url") or "").strip()
    parent_title = str(story.get("parent_title") or "").strip().casefold()
    number = story.get("episode_number")
    if not number:
        match = re.search(
            r"(?i)(?:episode|ep|chapter|part|எபிசோடு|பகுதி)[\s._:-]*(\d+)",
            str(story.get("title") or ""),
        )
        number = int(match.group(1)) if match else None
    try:
        if int(number or 0) == 1:
            return story
    except (TypeError, ValueError):
        pass

    catalog_path = Path("data/v14_episode_catalog.json")
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    for series_url, entry in catalog.get("stories", {}).items():
        same_series = (
            (parent_url and (parent_url == series_url
                             or parent_url == entry.get("parent_url")))
            or (parent_title and parent_title
                == str(entry.get("title") or "").strip().casefold())
        )
        if not same_series:
            continue
        episodes = entry.get("episodes", {})
        first = [
            episode for episode in episodes.values()
            if str(episode.get("episode_number") or "").strip() == "1"
            and str(episode.get("link") or "").strip()
        ]
        if first:
            first.sort(key=lambda item: str(item.get("link", "")))
            return first[0]
    if link:
        try:
            if int(number or 0) == 1:
                return story
        except (TypeError, ValueError):
            pass
    return None


def _prepare_one_hourly_media(outdir: str | Path, story_url: str | None = None) -> dict:
    """Generate promo and episode videos for one selected owned chapter."""
    if not _enabled():
        return {"status": "disabled", "generated": []}

    root = Path(outdir).resolve()
    preview_path = root / "image_post_preview.json"
    if not preview_path.is_file():
        return {"status": "no_story_preview", "generated": []}
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    manifests = preview.get("story_manifests", [])
    if not manifests:
        return {"status": "no_story_manifest", "generated": []}

    manifest_path = None
    for relative in manifests:
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            continue
        candidate_manifest = json.loads(candidate.read_text(encoding="utf-8"))
        if not story_url or str(candidate_manifest.get("story", {}).get("link", "")).strip() == story_url:
            manifest_path = candidate
            break
    if manifest_path is None:
        return {"status": "invalid_story_manifest", "generated": []}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    story = manifest.get("story", {})
    title = str(story.get("title", "")).strip()
    story_url = str(story.get("link", "")).strip()
    if not title or not owned_story_url(story_url):
        return {"status": "invalid_owned_story", "generated": []}

    key = hashlib.sha256(story_url.encode("utf-8")).hexdigest()[:16]
    target = root / "hourly_media" / key
    target.mkdir(parents=True, exist_ok=True)

    # Zero-API CPU mode: turn the existing reviewed story artwork into a
    # motion-comic MP4 with subtitles. This is not generative text-to-video.
    local_video = os.getenv("CT_V14_LOCAL_VIDEO_ENABLED", "false").lower() == "true"
    api_enabled = os.getenv("ENABLE_AI_MEDIA_API", "false").lower() == "true"
    if local_video:
        try:
            assets = manifest.get("assets", {})
            poster_rel = (manifest.get("source_artwork") or assets.get("instagram_story")
                          or assets.get("instagram_feed"))
            if not isinstance(poster_rel, str) or not poster_rel:
                raise ValueError("Story artwork is missing")
            poster = (manifest_path.parent / poster_rel).resolve()
            if not poster.is_relative_to(root) or not poster.is_file():
                raise ValueError("Story artwork is outside the approved output folder")
            try:
                reel_seconds = max(60, min(int(os.getenv(
                    "CT_V14_REEL_SECONDS", "90")), 180))
            except ValueError:
                reel_seconds = 90
            # Each output uses this manifest's exact episode URL, title and source text.
            episode_url = story_url
            raw_episode_number = story.get("episode_number")
            title_match = re.search(
                r"(?i)(?:episode|ep|chapter|part|எபிசோடு|பகுதி)[\s._:-]*(\d+)",
                title,
            )
            url_match = re.search(
                r"(?i)(?:episode|ep|chapter|part)[\s._:-]*(\d+)",
                urlsplit(story_url).path,
            )
            candidates = []
            for value in (
                raw_episode_number,
                title_match.group(1) if title_match else None,
                url_match.group(1) if url_match else None,
            ):
                if value not in (None, ""):
                    try:
                        candidates.append(int(value))
                    except (TypeError, ValueError):
                        raise ValueError("Episode number is not a valid integer")
            if not candidates or any(number <= 0 for number in candidates):
                raise ValueError("Episode number missing or invalid; refusing to create an unlabeled episode")
            if len(set(candidates)) != 1:
                raise ValueError(
                    "Episode number conflicts between story metadata, title and URL"
                )
            episode_number = candidates[0]
            series_title = str(
                story.get("parent_title") or story.get("series_title")
                or story.get("series_name") or ""
            ).strip()
            if not series_title:
                series_title = re.sub(
                    r"(?i)(?:[-_ ]+(?:episode|ep|chapter|part|எபிசோடு|பகுதி)[-_ ]*\d+.*)$",
                    "", title,
                ).replace("-", " ").replace("_", " ").strip()
            if not series_title:
                raise ValueError("Series title missing; refusing to publish an unnamed episode")
            chapter = _chapter_text(story_url)
            full_episode_chapter = chapter
            reel_dir = target / "reel"
            long_dir = target / "youtube_full_episode"
            scene_dir = manifest_path.parent / "scenes"
            reel_path = _episode_reel(
                story, poster, reel_dir, reel_seconds, scene_dir,
                narration_text=chapter, output_name="instagram_reel_9x16.mp4",
            )
            # Instagram feed video uses the same chapter excerpt in a 4:5 canvas.
            instagram_dir = target / "instagram_video"
            instagram_path = _episode_reel(
                story, poster, instagram_dir, reel_seconds, scene_dir,
                narration_text=chapter, output_name="instagram_video_4x5.mp4",
                output_size=(720, 900),
            )
            # The same vertical master is valid for YouTube Shorts; keep a named copy
            # and matching sidecars so it can be queued independently per platform.
            shorts_dir = target / "youtube_shorts"
            shorts_dir.mkdir(parents=True, exist_ok=True)
            short_path = shorts_dir / "youtube_short_9x16.mp4"
            shutil.copy2(reel_path, short_path)
            for sidecar in ("narration.wav", "subtitles.srt"):
                source_sidecar = reel_dir / sidecar
                if source_sidecar.is_file():
                    shutil.copy2(source_sidecar, shorts_dir / sidecar)
            long_seconds = max(60, min(3600, len(full_episode_chapter) // 12))
            long_path = _episode_reel(
                story, poster, long_dir, long_seconds, scene_dir,
                narration_text=full_episode_chapter,
                output_name="youtube_full_episode_16x9.mp4",
                is_full_episode=True,
            )
            video_path = reel_path
            outputs = (video_path, instagram_path, short_path, long_path)
            if any(not path.is_relative_to(root) or not path.is_file()
                   for path in outputs):
                raise ValueError("One or more local episode videos were not created safely")
            video_rel = str(reel_path.relative_to(root))
            instagram_rel = str(instagram_path.relative_to(root))
            short_rel = str(short_path.relative_to(root))
            long_rel = str(long_path.relative_to(root))
            generated = ["instagram_reel_9x16", "instagram_feed_video_4x5",
                         "youtube_short_9x16", "full_chapter_youtube_video",
                         "source_text_tamil_subtitles"]
            voiced = os.getenv("CT_V14_LOCAL_VOICE_ENABLED", "true").lower() == "true"
            if voiced:
                generated.extend(["voice", "video_with_voice"])
            preview["generated_media"] = [{
                "story_url": story_url,
                "story_title": title,
                "video_file": video_rel,
                "video_sha256": _sha(reel_path),
                "video_with_voice_file": video_rel if voiced else None,
                "video_with_voice_sha256": _sha(reel_path) if voiced else None,
                "instagram_video_file": instagram_rel,
                "instagram_video_sha256": _sha(instagram_path),
                "youtube_short_file": short_rel,
                "youtube_short_sha256": _sha(short_path),
                "youtube_full_episode_file": long_rel,
                "youtube_full_episode_sha256": _sha(long_path),
                "series_title": series_title,
                "episode_number": episode_number,
                "youtube_full_episode_story_url": episode_url,
                "youtube_full_episode_story_title": title,
                "youtube_full_episode_episode_number": episode_number,
                "youtube_full_episode_source_text_chars": len(full_episode_chapter),
                "youtube_full_episode_voice_file": (
                    str(Path(long_rel).with_name("narration.wav")) if voiced else None
                ),
                "reel_subtitles_file": str(Path(video_rel).with_name("subtitles.srt")),
                "instagram_video_subtitles_file": str(
                    Path(instagram_rel).with_name("subtitles.srt")
                ),
                "youtube_short_subtitles_file": str(
                    Path(short_rel).with_name("subtitles.srt")
                ),
                "youtube_full_episode_subtitles_file": str(
                    Path(long_rel).with_name("subtitles.srt")
                ),
                "youtube_full_episode_caption": (
                    f"{title} | Full Tamil Story Episode {episode_number or ''}\n\n"
                    f"இந்த வீடியோவில் இந்தத் தொடரின் Episode {episode_number or ''} முழு தமிழ் கதை narration உள்ளது.\n"
                    f"முழுக் கதையைப் படிக்க: {episode_url}\n"
                    f"Full episode video: CartoonTamilan Official YouTube Channel\n"
                    "Original Tamil stories and anime-style fiction from CartoonTamilan.in.\n\n"
                    "#TamilStories #TamilStory #TamilAnime #CartoonTamilan"
                ),
                "reel_caption": (
                    f"{title} | Episode {episode_number or ''} | Tamil Story Reel\n\n"
                    f"முழுக் கதையைப் படிக்க: {story_url}\n"
                    "முழு வீடியோவைப் பார்க்க: CartoonTamilan Official YouTube Channel\n\n"
                    "#TamilStories #TamilReels #TamilAnime #CartoonTamilan"
                ),
                "instagram_video_caption": (
                    f"{title} | Tamil Story Video\n\n"
                    f"முழுக் கதையைப் படிக்க: {story_url}\n"
                    "முழு வீடியோவைப் பார்க்க: CartoonTamilan Official YouTube Channel\n"
                    "#TamilStories #TamilAnime #CartoonTamilan"
                ),
                "youtube_short_caption": (
                    f"{title} | Episode {episode_number or ''} | Tamil Story Short\n\n"
                    f"முழுக் கதையைப் படிக்க: {story_url}\n"
                    "முழு episode video: CartoonTamilan Official YouTube Channel\n"
                    "#TamilStories #YouTubeShorts #TamilStory"
                ),
                "voice_file": str(Path(video_rel).with_name("narration.wav")) if voiced else None,
                "source_text_chars": len(chapter),
                "youtube_full_episode_source_episode": episode_number,
                "voice_speed": float(os.getenv("CT_TAMIL_VOICE_SPEED", "1.3")),
                "reel_duration_target_seconds": reel_seconds,
                "generated": generated,
                "status": "draft_review_required",
                "published": False,
                "requires_human_review": True,
                "story_accuracy": "narration uses extracted owned chapter text verbatim; artwork is motion-comic stills",
            }]
            preview["multimedia_generation"] = {
                "status": "generated_local_episode_videos",
                "generated": generated,
                "errors": [],
                "published": False,
                "provider": "local_ffmpeg",
            }
            _write_json(preview_path, preview)
            return {
                "status": "generated_local_episode_videos",
                "generated": generated,
                "errors": [],
                "story_url": story_url,
                "reel_file": video_rel,
                "instagram_video_file": instagram_rel,
                "youtube_short_file": short_rel,
                "youtube_full_episode_file": long_rel,
                "youtube_full_episode_story_url": episode_url,
                "voice_speed": float(os.getenv("CT_TAMIL_VOICE_SPEED", "1.3")),
                "published": False,
            }
        except Exception as exc:
            preview["generated_media"] = []
            preview["multimedia_generation"] = {
                "status": "failed",
                "generated": [],
                "errors": [{"asset": "local_video",
                            "error_type": type(exc).__name__,
                            "reason": str(exc)[:300]}],
                "published": False,
                "provider": "local_ffmpeg",
            }
            _write_json(preview_path, preview)
            return {
                "status": "failed",
                "generated": [],
                "errors": [{"asset": "local_video",
                            "error_type": type(exc).__name__,
                            "reason": str(exc)[:300]}],
                "story_url": story_url,
                "published": False,
            }

    prompt = (
        "Create a polished, original, text-free cinematic anime illustration "
        "for a Tamil novel promotion. Use only the story title as a broad mood "
        "cue; do not infer or depict specific plot events, characters, places, "
        "costumes, weapons or relationships. No logos, letters or watermark. "
        f"Story title: {title}"
    )
    generated = []
    errors = []
    image_file = voice_file = video_file = combined_file = None

    try:
        image_provider = os.getenv("CT_V14_QUEUE_IMAGE_PROVIDER", "gemini").strip()
        image_file = generate_image(
            prompt, manifest_path.parent / "hourly_ai_source_art.png",
            provider=image_provider,
            aspect_ratio="4:5", rights_confirmed=True,
        )
        title_for_poster = manifest.get("title") or title[:85]
        pack = render_pack(
            image_file, title_for_poster,
            manifest_path.parent / "hourly_ai_creatives",
            story_url=story_url,
        )
        assets = {
            kind: str(Path(row["file"]).resolve().relative_to(manifest_path.parent.resolve()))
            for kind, row in pack["assets"].items()
        }
        audit = validate_assets(manifest_path.parent, assets)
        if not audit.get("passed"):
            raise RuntimeError("AI poster artwork failed image quality checks")
        manifest["source_artwork"] = str(
            image_file.resolve().relative_to(manifest_path.parent.resolve())
        )
        manifest["assets"] = assets
        manifest["art_provenance"] = {
            "backend": image_provider,
            "generated": True,
            "story_accuracy": "title-inspired generic art; plot accuracy not claimed",
            "review_required": True,
        }
        manifest["art_prompt"] = prompt
        manifest["creative_qa"] = audit
        manifest["visual_reviewed"] = False
        manifest["status"] = "draft_review_required"
        manifest["published"] = False
        _write_json(manifest_path, manifest)
        # Update already-exported platform drafts from the source manifest.
        from ctos.platforms import export_platform_drafts
        export_platform_drafts(manifest_path)
        preview = json.loads(preview_path.read_text(encoding="utf-8"))
        for post in preview.get("posts", []):
            if post.get("story_url") != story_url:
                continue
            variant = PLATFORM_IMAGE.get(post.get("platform"))
            if variant not in pack["assets"]:
                continue
            image = Path(pack["assets"][variant]["file"]).resolve()
            post["image_file"] = str(image.relative_to(root))
            post["image_sha256"] = _sha(image)
            post["dimensions"] = list(pack["assets"][variant]["size"])
            post["artwork_provider"] = image_provider
            post["status"] = "draft_review_required"
            post["published"] = False
        preview["art_mode"] = "ai_provider"
        generated.append("image")
    except Exception as exc:
        errors.append({"asset": "image", "error_type": type(exc).__name__})

    if not image_file:
        preview["generated_media"] = []
        preview["multimedia_generation"] = {
            "status": "failed", "generated": [],
            "errors": errors, "published": False,
        }
        _write_json(preview_path, preview)
        return {
            "status": "failed", "generated": [], "errors": errors,
            "story_url": story_url, "published": False,
        }

    voice_text = (
        f"{title}. கார்ட்டூன் தமிழனில் அசல் தமிழ் கதையைப் படியுங்கள்."
    )
    try:
        voice_provider = os.getenv("CT_V14_QUEUE_VOICE_PROVIDER", "azure").strip()
        extension = "wav" if voice_provider == "azure" or voice_provider == "gemini" else "mp3"
        voice_file = generate_voice(
            voice_text, target / f"story_cta.{extension}",
            provider=voice_provider, language="ta-IN",
            style="Warm, clear Tamil promotional narration.",
            rights_confirmed=True,
        )
        generated.append("voice")
    except Exception as exc:
        errors.append({"asset": "voice", "error_type": type(exc).__name__})

    try:
        video_provider = os.getenv("CT_V14_QUEUE_VIDEO_PROVIDER", "xai").strip()
        duration = max(1, min(int(os.getenv("CT_V14_QUEUE_VIDEO_SECONDS", "8")), 15))
        video_file = generate_video(
            "Create an original, atmospheric, text-free animated promo teaser "
            "for a Tamil novel. Use only the title as a broad mood cue; do not "
            "invent named characters or plot events. No logos, captions or watermark. "
            f"Title: {title}",
            target / "story_teaser.mp4", provider=video_provider,
            duration_seconds=duration, rights_confirmed=True,
        )
        generated.append("video")
        if voice_file:
            try:
                combined_file = _mux_voice(
                    video_file, voice_file, target / "story_teaser_with_voice.mp4"
                )
                generated.append("video_with_voice")
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                errors.append({"asset": "video_voice_mux", "error_type": type(exc).__name__})
    except Exception as exc:
        errors.append({"asset": "video", "error_type": type(exc).__name__})

    if image_file:
        preview["generated_media"] = [{
            "story_url": story_url,
            "story_title": title,
            "image_file": str(image_file.resolve().relative_to(root)),
            "image_sha256": _sha(image_file),
            "voice_file": (
                str(voice_file.resolve().relative_to(root)) if voice_file else None
            ),
            "video_file": (
                str(video_file.resolve().relative_to(root)) if video_file else None
            ),
            "video_sha256": _sha(video_file) if video_file else None,
            "video_with_voice_file": (
                str(combined_file.resolve().relative_to(root))
                if combined_file else None
            ),
            "video_with_voice_sha256": _sha(combined_file) if combined_file else None,
            "generated": generated,
            "status": "draft_review_required",
            "published": False,
            "requires_human_review": True,
            "story_accuracy": "title-inspired promo; not a plot summary or full-story narration",
        }]
    else:
        preview["generated_media"] = []
    preview["multimedia_generation"] = {
        "status": "partial" if errors else "generated",
        "generated": generated,
        "errors": errors,
        "published": False,
    }
    _write_json(preview_path, preview)
    return {
        "status": preview["multimedia_generation"]["status"],
        "generated": generated,
        "errors": errors,
        "story_url": story_url,
        "published": False,
    }

def prepare_hourly_media(outdir: str | Path) -> dict:
    """Generate media for every selected episode manifest (normally three/day)."""
    if not _enabled():
        return {"status": "disabled", "generated": [], "errors": []}
    root = Path(outdir).resolve()
    preview_path = root / "image_post_preview.json"
    if not preview_path.is_file():
        return {"status": "no_story_preview", "generated": [], "errors": []}
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    manifests = preview.get("story_manifests", [])
    completed, errors, generated = [], [], []
    if not manifests:
        detail = {
            "status": "no_selected_stories",
            "generated": [],
            "errors": [{"asset": "story_selection",
                        "error_type": "NoStoryManifests",
                        "reason": "image_post_preview.json has no selected story manifests"}],
            "generated_media_count": 0,
            "published": False,
            "provider": "local_ffmpeg",
        }
        preview["multimedia_generation"] = detail
        _write_json(preview_path, preview)
        return detail
    for relative in manifests:
        try:
            manifest_path = (root / relative).resolve()
            if not manifest_path.is_relative_to(root) or not manifest_path.is_file():
                raise ValueError("Invalid selected episode manifest")
            story = json.loads(manifest_path.read_text(encoding="utf-8")).get("story", {})
            result = _prepare_one_hourly_media(outdir, str(story.get("link") or ""))
            if result.get("status") in {"generated_local_episode_videos", "generated"}:
                current = json.loads(preview_path.read_text(encoding="utf-8"))
                completed.extend(current.get("generated_media", []))
                generated.extend(result.get("generated", []))
            else:
                errors.extend(result.get("errors") or [{"story_url": story.get("link"), "status": result.get("status")}])
        except Exception as exc:
            errors.append({"story_url": story.get("link"), "error_type": type(exc).__name__,
                           "reason": str(exc)[:300]})
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    # Keep one media record per selected story; do not overwrite earlier episodes.
    by_url = {}
    for item in completed:
        if isinstance(item, dict) and item.get("story_url"):
            by_url[item["story_url"]] = item
    preview["generated_media"] = list(by_url.values())
    status = "generated_local_episode_videos" if completed and not errors else (
        "partial" if completed else "failed"
    )
    preview["multimedia_generation"] = {
        "status": status, "generated": sorted(set(generated)),
        "errors": errors, "published": False, "provider": "local_ffmpeg",
    }
    _write_json(preview_path, preview)
    return {"status": status, "generated": sorted(set(generated)),
            "errors": errors, "generated_media_count": len(by_url), "published": False}


__all__ = ["prepare_hourly_media"]
