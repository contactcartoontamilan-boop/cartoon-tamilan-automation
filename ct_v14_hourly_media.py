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

from ct_v14_episode_cards import (REEL_DESCRIPTION, REEL_OUTRO,
                                 episode_labels, overlay, readable, scene_canvas, sentence_end,
                                 subtitle_panel)
from ct_v14_open_generative_ai import episode_scenes, scene_brief, supports_chapter
from ct_multimedia import generate_image, generate_video, generate_voice
from ctos.creative import render_pack
from ct_v15_editorial import story_caption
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
    from PIL import Image

    candidates = [scene_dir / f"scene_{index + 1:02d}.{ext}"
                  for ext in ("png", "jpg", "jpeg", "webp")]
    for path in candidates:
        if path.is_file():
            with Image.open(path) as source:
                digest = hashlib.sha256(source.convert("RGB").tobytes()).digest()
                if digest not in used:
                    used.add(digest)
                    scene_canvas(source, dimensions, index).save(destination)
                    return
    with Image.open(cover) as source:
        scene_canvas(source, dimensions, index).save(destination)


def _speak_mixed_tamil(neural, spoken, path):
    """Keep Tamil on the configured model and read embedded English terms locally."""
    spoken = spoken.replace("CartoonTamilan Official YouTube Channel", "கார்ட்டூன் தமிழன் யூடியூப் சேனல்")
    spoken = spoken.replace("CartoonTamilan.in", "கார்ட்டூன் தமிழன் டாட் இன்")
    from ct_v20_intelligence import speech_text
    spoken = speech_text(spoken)
    # Pronunciation aliases are speech-only; never change canonical title or caption.
    for original, phonetic in (
        ("The Apothecary Diaries","தி அபாதகரி டைரீஸ்"),
        ("A New Way for Sanctification","அ நியூ வே ஃபார் சான்டிஃபிகேஷன்"),
        ("The Heavenly Fate Villain","தி ஹெவன்லி ஃபேட் வில்லன்"),
        ("Fire Emblem","ஃபயர் எம்ப்ளம்"),
        ("Golden Portal","கோல்டன் போர்டல்"),
        ("Expansion Pass","எக்ஸ்பான்ஷன் பாஸ்"),
        ("DLC","டி எல் சி"),
    ):
        spoken=re.sub(r"(?<![A-Za-z])"+re.escape(original)+r"(?![A-Za-z])",lambda _:phonetic,spoken,flags=re.I)
    # Preserve quoted Bengali source text rather than silently skipping it.
    # Explicit local fallback; not a Tamil translation or same-speaker voice.
    if any(ch.isalpha() and not (ch.isascii() or 0x0B80<=ord(ch)<=0x0BFF or 0x0980<=ord(ch)<=0x09FF) for ch in spoken):
        raise ValueError("Unsupported narration script; translation required")
    if re.search(r"[\u0980-\u09ff]", spoken):
        parts=re.split(r"([\u0980-\u09ff]+(?:\s+[\u0980-\u09ff]+)*)",spoken)
        with tempfile.TemporaryDirectory(dir=path.parent) as d:
            with wave.open(str(path),"wb") as out:
                out.setparams((1,2,24000,0,"NONE","not compressed"))
                for i,part in enumerate(parts):
                    if not any(ch.isalnum() for ch in part):continue
                    clip=Path(d)/f"part-{i}.wav"
                    if re.search(r"[\u0980-\u09ff]",part):
                        raw=clip.with_suffix(".raw.wav")
                        subprocess.run(["espeak-ng","-v","bn+f3","-s","150","-w",str(raw),"--stdin"],
                                       input=part,text=True,check=True,timeout=45)
                        subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(raw),"-ar","24000","-ac","1","-c:a","pcm_s16le",str(clip)],check=True,timeout=45)
                    else:
                        _speak_mixed_tamil(neural,part,clip)
                    with wave.open(str(clip),"rb") as src:
                        if (src.getnchannels(),src.getsampwidth(),src.getframerate())!=(1,2,24000) or not src.getnframes():
                            raise ValueError("Mixed narration invalid PCM")
                        out.writeframesraw(src.readframes(src.getnframes()))
        return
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
        if os.getenv("CT_V15_AUTO_LOCAL_SCENES", "").lower() == "true":
            from ct_v15_master_pilot import tamil_model
            configured_model_dir = str(tamil_model(Path.cwd()))
            os.environ["CT_TAMIL_MODEL_DIR"] = configured_model_dir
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
        import onnxruntime
        onnxruntime.disable_telemetry_events()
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
            from array import array
            samples = clip.readframes(count)
            if count < rate // 8 or max((abs(v) for v in array("h", samples)), default=0) < 200:
                raise ValueError(f"Narration missing or silent for cue {index+1}")
            return rate, max(36, math.ceil(24 * count / rate) + (9 if sentence_end(cues[index]) else 5)), samples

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

        if not short:
            for index, caption in enumerate(cues):
                append_clip(caption, make_clip(index))
        else:
            append_clip(cues[0], make_clip(0))
            pending = []
            duration = 0
            for index in range(1, len(cues)-1):
                clip = make_clip(index)
                pending.append((cues[index], clip))
                duration += clip[1]
                total = boundaries[-1] + outro[1]
                if total + duration > 180*24:
                    break
                if not sentence_end(cues[index]) and index != len(cues)-2:
                    continue
                if total >= 60*24 and total + duration > seconds*24:
                    break
                for caption, clip in pending:
                    append_clip(caption, clip)
                pending.clear()
                duration = 0
                if boundaries[-1] + outro[1] >= seconds*24:
                    break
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




def _v15_master_rendered_audio(source: Path) -> None:
    """Opt-in mastering of a freshly rendered file in its private work directory."""
    from ct_v15_audio_preview import measure, ffmpeg

    if shutil.disk_usage(source.parent).free < source.stat().st_size * 2 + 256 * 1024**2:
        raise ValueError("Insufficient space for audio mastering")
    before = measure(source)
    pairs = (("measured_I", "input_i"), ("measured_TP", "input_tp"),
             ("measured_LRA", "input_lra"), ("measured_thresh", "input_thresh"),
             ("offset", "target_offset"))
    filt = "loudnorm=I=-17:TP=-2.5:LRA=8" + "".join(
        ":" + dest + "=" + str(float(before[src])) for dest, src in pairs
    ) + ":linear=true"
    target = source.with_name("v15_mastered_" + source.name)
    ffmpeg(["-v", "error", "-n", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0",
            "-c:v", "copy", "-af", filt, "-ar", "48000", "-c:a", "aac",
            "-b:a", "160k", "-movflags", "+faststart", str(target)], 900)
    after = measure(target)
    peak, loudness = float(after["input_tp"]), float(after["input_i"])
    if not math.isfinite(peak) or not math.isfinite(loudness) or peak > -1 or not -19 <= loudness <= -15:
        raise ValueError("V15 mastered audio did not pass loudness/peak quality gate")
    if target.stat().st_size > 512 * 1024**2:
        raise ValueError("V15 video exceeds existing uploader size limit")
    target.replace(source)


def _episode_reel(story: dict, artwork: Path, folder: Path, seconds: int,
                  scene_dir: Path, *, narration_text: str | None = None,
                  output_name: str = "teaser.mp4", is_full_episode: bool = False,
                  output_size: tuple[int, int] | None = None,
                  studio_scenes: dict[int, Path] | None = None) -> Path:
    """Render a source-faithful episode video in a requested social aspect ratio."""
    from poster_generator import require_tamil_shaping
    from PIL import Image, ImageOps
    require_tamil_shaping()

    series_name, episode_badge = episode_labels(story)
    youtube_short = output_name == "youtube_short_9x16.mp4" and not is_full_episode
    opening = f"{series_name}. {episode_badge}."
    palettes = (
        ("#102A43", "#65D6C4"),
        ("#2C1E4A", "#C6A8FF"),
        ("#45202A", "#FFB86B"),
        ("#163B5C", "#7DD3FC"),
        ("#34351D", "#E9D66B"),
    )
    series_digest = hashlib.sha256(series_name.casefold().encode("utf-8")).digest()
    _, series_accent = palettes[series_digest[0] % len(palettes)]
    source_text = str(narration_text or story.get("summary") or "").strip()
    if not source_text:
        raise ValueError("No story text available for voice-over")
    body_cues = _split_cues(source_text, 105)
    if is_full_episode:
        cues = [opening, *body_cues]
    elif youtube_short:
        # Use the chapter opening verbatim for the teaser, with a YouTube-specific CTA.
        cues = [opening, *body_cues, "முழு எபிசோடையும் கார்ட்டூன் தமிழன் யூடியூப் சேனலில் பாருங்கள். அடுத்த கதைக்குச் சந்தா செலுத்துங்கள்."]
    else:
        cues = [opening, *body_cues, REEL_OUTRO]

    folder.mkdir(parents=True, exist_ok=True)
    frame_width, frame_height = output_size or (
        (1280, 720) if is_full_episode else (720, 1280)
    )
    cinematic = os.getenv("CT_V15_RENDER_PROFILE", "").strip() == "fullhd_mastered"
    if cinematic:
        disk = shutil.disk_usage(folder)
        if disk.used / disk.total >= .75:
            raise ValueError("V15 rendering paused: disk usage at least 75%")
        frame_width, frame_height = frame_width * 3 // 2, frame_height * 3 // 2
        frame_width -= frame_width % 2
        frame_height -= frame_height % 2
    frame_size = (frame_width, frame_height)
    frames = seconds * 24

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
        # Preserve registered cue-matched visuals, but schedule generated
        # atmospheric backgrounds by narration time to avoid cue-count aliasing.
        local_pool = []
        if studio_scenes:
            for value in studio_scenes.values():
                if value.parent.parent.name == "local-scenes" and value not in local_pool:
                    local_pool.append(value)
        input_count = 0
        if youtube_short:
            series_accent = "#FFD166"
        for index, cue in enumerate(cues):
            image = work / f"shot_{index}.png"
            outro = not is_full_episode and index == len(cues)-1
            asset = studio_scenes.get(index) if studio_scenes and index > 0 and not outro else None
            if asset and asset in local_pool and is_full_episode:
                # Rotate at roughly 30-second intervals; no changes to exact
                # scene registrations, narration or subtitle timing.
                slot = int((boundaries[index] + boundaries[index+1]) / (2 * 24 * 14))
                asset = local_pool[slot % len(local_pool)]
            shot_frames = boundaries[index + 1] - boundaries[index]
            stream = input_count
            if asset and asset.suffix == ".mp4":
                subtitle_panel(frame_size, cue).save(image)
                inputs.extend(["-protocol_whitelist", "file", "-f", "mov", "-i", str(asset),
                               "-i", image.name])
                input_count += 2
                filters.append(
                    f"[{stream}:V:0]setpts=PTS-STARTPTS,fps=24,"
                    f"scale={frame_width}:{frame_height}:force_original_aspect_ratio=decrease:"
                    f"force_divisible_by=2,pad={frame_width}:{frame_height}:(ow-iw)/2:(oh-ih)/2:"
                    f"color=0x0b1420,setsar=1,tpad=stop_mode=clone:stop={shot_frames},"
                    f"trim=end_frame={shot_frames},setpts=PTS-STARTPTS[clip{index}];"
                    f"[clip{index}][{stream+1}:v]overlay=eof_action=repeat,format=yuv420p[s{index}]"
                )
                continue
            if asset:
                image_source=asset
                if cinematic and asset.parent.parent.name == "local-scenes":
                    from ct_v15_enhance import enhanced
                    image_source=enhanced(asset)
                with Image.open(image_source) as source:
                    if cinematic and asset.parent.parent.name == "local-scenes":
                        # Atmospheric scenes have no subject to crop. Fill the entire frame.
                        from PIL import ImageEnhance, ImageFilter
                        frame = ImageOps.fit(source.convert("RGB"), frame_size, method=Image.Resampling.LANCZOS)
                        frame = ImageEnhance.Contrast(frame).enhance(1.06).filter(ImageFilter.UnsharpMask(radius=1.3,percent=65,threshold=3))
                    else:
                        frame = ImageOps.pad(source.convert("RGB"), frame_size, color="#0b1420")
            else:
                _scene_picture(index, cue, artwork, scene_dir, image, used, frame_size)
                with Image.open(image) as source:
                    frame = source.convert("RGB")
            frame = overlay(frame, cue, index, series_name, episode_badge, series_accent,
                            outro=outro)
            frame.save(image)
            inputs.extend(["-i", image.name])
            input_count += 1
            filters.append(
                f"[{stream}:v]zoompan=z='1+0.055*on/{shot_frames}':"
                f"x='(iw-iw/zoom)*{0.36 if index%2==0 else 0.64}':y='ih/2-ih/zoom/2':d={shot_frames}:"
                f"s={frame_width}x{frame_height}:fps=24,setsar=1,format=yuv420p[s{index}]"
            )
        sequence = "".join(f"[s{i}]" for i in range(len(cues)))
        filters.append(sequence + f"concat=n={len(cues)}:v=1:a=0[out]")
        audio = ["-an"]
        mood_audio = os.getenv("CT_V15_MOOD_AUDIO", "").lower() == "true"
        sound_design_enabled = voiced and (mood_audio or (
            not is_full_episode
            and os.getenv("CT_V14_REEL_SOUND_DESIGN_ENABLED", "true").lower() == "true"
        ))
        music_path = work / "music_bed.wav"
        effects_path = work / "scene_effects.wav"
        if sound_design_enabled:
            if mood_audio:
                from ct_v15_sound import original_bed
                from ct_v15_visual import theme_for
                original_bed(music_path,effects_path,boundaries,cues,theme_for(series_name+" "+str(story.get("title",""))), style="tamil", seed=str(story.get("link",""))+ ("|youtube_short" if youtube_short else "|instagram" if not is_full_episode else "|full_episode"))
            else:
                _create_reel_sound_design(music_path, effects_path, boundaries, cues)
        if voiced:
            inputs.extend(["-i", "narration.wav"])
            voice_index = input_count
            if sound_design_enabled:
                inputs.extend(["-i", music_path.name, "-i", effects_path.name])
                music_index = voice_index + 1
                effects_index = voice_index + 2
                filters.append(
                    f"[{voice_index}:a]highpass=f=75,acompressor=threshold=0.1:ratio=2:attack=12:release=180,"
                    "loudnorm=I=-16:TP=-2:LRA=7,"
                    "pan=stereo|c0=c0|c1=c0[voice_src];"
                    "[voice_src]asplit=2[voice_sc][voice_mix];"
                    f"[{music_index}:a]volume=0.8,pan=stereo|c0=c0|c1=c0[music];"
                    "[music][voice_sc]sidechaincompress=threshold=0.035:ratio=4:"
                    "attack=25:release=350[ducked_music];"
                    f"[{effects_index}:a]volume=0.65,pan=stereo|c0=c0|c1=c0[sfx];"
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
            from ct_v14_video_publish import _require_audio
            if cinematic:
                _v15_master_rendered_audio(work / output_name)
            _require_audio(work / output_name)
            (work / "narration.wav").replace(folder / "narration.wav")
        if (work / "music-provenance.json").is_file():
            (work / "music-provenance.json").replace(folder / "music-provenance.json")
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
    title = readable(story.get("title"))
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
            series_title, _ = episode_labels(story)
            chapter = _chapter_text(story_url)
            full_episode_chapter = chapter
            reel_dir = target / "reel"
            long_dir = target / "youtube_full_episode"
            scene_dir = manifest_path.parent / "scenes"
            source_cues = _split_cues(chapter, 105)
            studio_scenes = episode_scenes(story_url, source_cues)
            from ct_v20_intelligence import reference_scenes
            studio_scenes = reference_scenes(story, source_cues, studio_scenes)
            v15_auto = os.getenv("CT_V15_AUTO_LOCAL_SCENES", "false").lower() == "true"
            if v15_auto:
                if api_enabled or not os.getenv("CT_V14_LOCAL_VOICE_ENABLED", "true").lower() == "true":
                    raise ValueError("V15 local creative mode requires local voice and disabled AI media API")
                from ct_v15_auto_scenes import local_cutaways
                from ct_v15_visual import theme_for
                studio_scenes = local_cutaways(story_url, source_cues, theme_for(series_title+" "+title), target, studio_scenes)
            if supports_chapter(story_url):
                brief_path = target / "studio_scene_brief.json"
                _write_json(brief_path, scene_brief(story_url, source_cues))
            reel_path = _episode_reel(
                story, poster, reel_dir, reel_seconds, scene_dir,
                narration_text=chapter, output_name="instagram_reel_9x16.mp4", studio_scenes=studio_scenes,
            )
            # Instagram feed video uses the same chapter excerpt in a 4:5 canvas.
            instagram_dir = target / "instagram_video"
            instagram_path = _episode_reel(
                story, poster, instagram_dir, reel_seconds, scene_dir,
                narration_text=chapter, output_name="instagram_video_4x5.mp4",
                output_size=(720, 900), studio_scenes=studio_scenes,
            )
            # Render independently for YouTube rather than copying Instagram.
            from ct_v20_intelligence import profile
            shorts_dir = target / "youtube_shorts"
            short_path = _episode_reel(
                story, poster, shorts_dir, min(reel_seconds, profile("youtube_short")["target_seconds"]), scene_dir,
                narration_text=chapter, output_name="youtube_short_9x16.mp4",
                studio_scenes=studio_scenes,
            )
            long_seconds = max(60, min(3600, len(full_episode_chapter) // 12))
            long_path = _episode_reel(
                story, poster, long_dir, long_seconds, scene_dir,
                narration_text=full_episode_chapter,
                output_name="youtube_full_episode_16x9.mp4",
                is_full_episode=True, studio_scenes=studio_scenes,
            )
            if v15_auto:
                from ct_v15_auto_scenes import technical_gate
                technical_gate(reel_path, long_path, target, instagram=instagram_path, youtube_short=short_path)
                if _sha(short_path) == _sha(reel_path):
                    raise ValueError("YouTube Short must be independently edited")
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
                "youtube_full_episode_caption": story_caption(
                    series_title, title, episode_number, episode_url,
                    chapter=full_episode_chapter, platform="youtube_full_episode"),
                "reel_caption": story_caption(
                    series_title, title, episode_number, story_url,
                    chapter=chapter, platform="instagram_reel"),
                "facebook_reel_caption": story_caption(
                    series_title, title, episode_number, story_url,
                    chapter=chapter, platform="facebook_reel"),
                "instagram_video_caption": story_caption(
                    series_title, title, episode_number, story_url,
                    chapter=chapter, platform="instagram_video"),
                "youtube_short_caption": story_caption(
                    series_title, title, episode_number, story_url,
                    chapter=chapter, platform="youtube_short"),
                "voice_file": str(Path(video_rel).with_name("narration.wav")) if voiced else None,
                "source_text_chars": len(chapter),
                "youtube_full_episode_source_episode": episode_number,
                "voice_speed": float(os.getenv("CT_TAMIL_VOICE_SPEED", "1.3")),
                "reel_duration_target_seconds": reel_seconds,
                "generated": generated,
                "status": "draft_review_required",
                "published": False,
                "requires_human_review": True,
                "studio_scene_count": len(studio_scenes),
                "v15_local_scene_mode": v15_auto,
                "v15_technical_gate": "pass" if v15_auto else "not_run",
                "story_accuracy": "narration uses extracted owned chapter text verbatim",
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
