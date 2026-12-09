#!/usr/bin/env python3
"""V15 offline media QA preview for recent V14 story bundles.
No publishing, deletion, API requests or model downloads. Writes a small review
report and contact sheets outside the production output tree.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from contextlib import closing

from PIL import Image, ImageDraw, ImageOps, ImageStat

ROOT = Path("output/v14/image_posts")
STATE = Path("data/v14_scheduler.sqlite3")
SCHEDULE = Path("data/v14_scheduled_posts.json")
BUNDLE = re.compile(r"batches/(?:feed|video)/\d{4}-\d{2}-\d{2}/\d{2}(?:-alternate-\d+)?")
SIZE_LIMIT = 512 * 1024 * 1024


def inside(root, value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing_asset_path")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("missing_or_outside_bundle")
    return path


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(cmd, timeout=90):
    result = subprocess.run(cmd, capture_output=True, timeout=timeout, check=True)
    return result.stdout, result.stderr


def visual_signature(im):
    # Middle frame region reduces influence of subtitle and brand overlays.
    w, h = im.size
    core = im.crop((w//8, h//5, w*7//8, h*3//5)).convert("L")
    small = core.resize((9, 8))
    pixels = list(small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata())
    return sum((pixels[y*9+x] > pixels[y*9+x+1]) << (y*8+x)
               for y in range(8) for x in range(8))


def distinct_groups(signatures, threshold=9):
    representatives = []
    for sig in signatures:
        if all((sig ^ rep).bit_count() > threshold for rep in representatives):
            representatives.append(sig)
    return len(representatives)


def sheet(frames, destination, columns=4):
    if not frames:
        return
    cell_w, cell_h = 180, 336
    canvas = Image.new("RGB", (columns*cell_w, math.ceil(len(frames)/columns)*cell_h), "#18212c")
    draw = ImageDraw.Draw(canvas)
    for i, (label, frame) in enumerate(frames):
        x, y = (i % columns)*cell_w, (i//columns)*cell_h
        im = ImageOps.contain(frame.convert("RGB"), (cell_w-12, cell_h-30))
        canvas.paste(im, (x+(cell_w-im.width)//2, y+4))
        draw.text((x+7, y+cell_h-19), label[:24], fill="white")
    canvas.save(destination, quality=86)


def probe(path):
    out, _ = run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                  "-of", "json", str(path)], timeout=30)
    return json.loads(out)


def audio_metrics(path, duration):
    # Bounded 30s excerpts, including the middle of a long episode.
    start = max(0, duration/2 - 15)
    _, stderr = run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
                    "-ss", str(start), "-i", str(path), "-t", "30", "-map", "0:a:0",
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=8:print_format=json,silencedetect=noise=-45dB:d=1",
                    "-f", "null", "-"], timeout=90)
    text = stderr.decode("utf-8", "replace")
    blocks = re.findall(r"\{[^{}]*\}", text, re.S)
    data = {}
    for block in reversed(blocks):
        try:
            row = json.loads(block)
            if "input_i" in row:
                data = row
                break
        except ValueError:
            continue
    def number(key):
        try:
            n = float(data[key])
            return round(n, 2) if math.isfinite(n) else None
        except (KeyError, TypeError, ValueError):
            return None
    return {"sample_start_seconds": round(start, 2), "sample_seconds": round(min(30, duration), 2),
            "integrated_lufs": number("input_i"), "true_peak_dbtp": number("input_tp"),
            "loudness_range": number("input_lra"),
            "silence_events": len(re.findall(r"silence_start:", text)),
            "scope": "sample_only_not_pronunciation_or_emotion_verification"}


def video_review(path, row, out, token, full, *, aspect=9/16):
    errors, warnings = [], []
    if path.stat().st_size > SIZE_LIMIT:
        errors.append("asset_exceeds_existing_uploader_limit")
    if row.get("video_sha256") and digest(path) != row["video_sha256"]:
        errors.append("video_hash_mismatch")
    meta = probe(path)
    streams = meta.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    duration = float(meta.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("invalid_duration")
    w, h = int(v.get("width", 0)), int(v.get("height", 0))
    if not w or not h or v.get("codec_name") != "h264":
        errors.append("missing_or_non_h264_video")
    if not a or a.get("codec_name") != "aac":
        errors.append("missing_or_non_aac_audio")
    if not full and (not 60 <= duration <= 180 or not w or abs(w/h - aspect) > .025):
        errors.append("short_duration_or_aspect_mismatch")
    if full and (not h or abs(w/h - 16/9) > .025):
        errors.append("full_episode_aspect_mismatch")
    if min(w,h) < 720:
        warnings.append("low_resolution")
    frames = []
    with TemporaryDirectory() as work:
        for i in range(12):
            t = duration * (i + .5) / 12
            dest = Path(work) / ("frame%02d.jpg" % i)
            run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(t), "-i", str(path),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", "-y", str(dest)], timeout=30)
            if dest.is_file():
                with Image.open(dest) as im:
                    frames.append(("%.1fs" % t, im.copy()))
    unique = distinct_groups([visual_signature(im) for _, im in frames])
    if len(frames) < 8:
        warnings.append("insufficient_visual_samples")
    elif unique < 4:
        warnings.append("possible_repeated_artwork_manual_review")
    if frames:
        sheet(frames, out / (token + "_frames.jpg"))
    audio = audio_metrics(path, duration) if a else {}
    if a:
        loudness = audio.get("integrated_lufs")
        peak = audio.get("true_peak_dbtp")
        if loudness is None or loudness < -23 or loudness > -10:
            warnings.append("audio_loudness_review")
        if peak is not None and peak > -1:
            warnings.append("audio_peak_review")
    return {"kind": "full_episode" if full else "short", "file": str(path),
            "width": w, "height": h, "duration_seconds": round(duration, 2),
            "sampled_frames": len(frames), "approx_distinct_visual_groups": unique,
            "audio": audio, "errors": errors, "warnings": warnings,
            "creative_review_required": ["story_accuracy", "character_consistency", "Tamil_subtitle_accuracy",
                                         "Tamil_voice_pronunciation_emotion", "music_balance", "rights"]}


def image_review(path, row):
    errors, warnings = [], []
    if row.get("image_sha256") and digest(path) != row["image_sha256"]:
        errors.append("image_hash_mismatch")
    with Image.open(path) as opened:
        im = opened.convert("RGB")
    w, h = im.size
    if max(w,h) < 1000 or min(w,h) < 600:
        warnings.append("low_resolution")
    preview = im.resize((128, 128)).convert("L")
    contrast = ImageStat.Stat(preview).stddev[0]
    if contrast < 12:
        warnings.append("low_global_contrast")
    return {"kind": "poster", "file": str(path), "width": w, "height": h,
            "global_contrast": round(contrast, 2), "errors": errors, "warnings": warnings,
            "creative_review_required": ["Tamil_text", "face_cropping", "title_hierarchy", "readability", "rights"]}, im


def select(root, limit):
    data = json.loads(SCHEDULE.read_text(encoding="utf-8"))
    with closing(sqlite3.connect(STATE.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        states = dict(db.execute("SELECT job_id,status FROM jobs"))
    groups = {}
    for job in data["jobs"]:
        bundle = job.get("bundle")
        if isinstance(bundle, str) and BUNDLE.fullmatch(bundle):
            groups.setdefault(bundle, []).append(job)
    recent = sorted(groups, key=lambda b: max(j["scheduled_at"] for j in groups[b]), reverse=True)
    chosen = []
    for kind in ("feed", "video"):
        for bundle in recent:
            jobs = groups[bundle]
            folder = (root / bundle).resolve()
            if not bundle.startswith("batches/"+kind+"/") or not folder.is_relative_to(root):
                continue
            if all(states.get(j["id"]) == "published" for j in jobs):
                continue
            if (folder/"social_queue.json").is_file():
                chosen.append(folder)
                break
    return chosen[:limit]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--max-bundles", type=int, choices=(1,2), default=2)
    args = p.parse_args()
    root, out = ROOT.resolve(), args.out.expanduser().resolve()
    if out.is_relative_to(root) or out.exists():
        raise SystemExit("Choose a new review directory outside production media")
    out.mkdir(parents=True)
    results, frames, seen = [], [], set()
    for folder in select(root, args.max_bundles):
        queue = json.loads((folder/"social_queue.json").read_text(encoding="utf-8"))
        for field, key in (("image_post_queue", "image_file"), ("reel_short_requirements", "video_file")):
            for row in queue.get(field, []):
                if not row.get(key):
                    continue
                full = row.get("platform") == "youtube_full_episode"
                try:
                    path = inside(folder, row[key])
                    identity = (str(path), full if key == "video_file" else "poster")
                    if identity in seen:
                        continue
                    seen.add(identity)
                    if key == "video_file":
                        token = hashlib.sha256(str(path).encode()).hexdigest()[:12]
                        result = video_review(path, row, out, token, full)
                    else:
                        result, im = image_review(path, row)
                        frames.append((row.get("platform", "poster"), im))
                    result["platform"] = row.get("platform")
                    results.append(result)
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                    results.append({"platform": row.get("platform"), "errors": [type(exc).__name__]})
    sheet(frames, out/"posters.jpg")
    summary = {"created_at": datetime.now(timezone.utc).isoformat(), "mode": "offline_review_only",
               "assets_checked": len(results), "technical_errors": sum(bool(r.get("errors")) for r in results),
               "review_warnings": sum(bool(r.get("warnings")) for r in results),
               "total_warning_flags": sum(len(r.get("warnings", [])) for r in results), "assets": results,
               "note": "No publish approval; visual and audio sample checks are not semantic AI verification."}
    (out/"report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="assets"}, ensure_ascii=False, indent=2))
    print("REVIEW_DIRECTORY:", out)


if __name__ == "__main__":
    main()
