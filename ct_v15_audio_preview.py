#!/usr/bin/env python3
"""Create an isolated audio-remastered preview of a reviewed story episode.
Never modifies the queue, original media, or published posts.
"""
import argparse
import json
import math
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path("output/v14/image_posts/batches").resolve()


def ffmpeg(args, timeout):
    result = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", *args],
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("FFmpeg failed; original media unchanged")
    return result.stderr


def measure(path):
    text = ffmpeg(["-v", "info", "-i", str(path), "-map", "0:a:0",
                   "-af", "loudnorm=I=-17:TP=-2.5:LRA=8:print_format=json",
                   "-f", "null", "-"], 900)
    for block in reversed(re.findall(r"\{[^{}]*\}", text, re.S)):
        try:
            data = json.loads(block)
            if all(k in data for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")):
                if all(math.isfinite(float(data[k])) for k in
                       ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")):
                    return data
        except (ValueError, TypeError):
            continue
    raise ValueError("Audio measurement missing or silent")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    rows = [r for r in report["assets"] if r.get("kind") == "full_episode"
            and r.get("file") and not r.get("errors")]
    if not rows:
        raise SystemExit("No reviewed full episode found")
    source = Path(rows[0]["file"]).resolve(strict=True)
    if not source.is_relative_to(ROOT) or source.suffix.lower() != ".mp4":
        raise SystemExit("Source outside story batches")
    out = args.out.expanduser().resolve()
    if out.exists() or out.is_relative_to(Path("output").resolve()) or out.suffix.lower() != ".mp4":
        raise SystemExit("Choose a new MP4 path outside production output")
    if not out.parent.is_dir():
        raise SystemExit("Output parent missing")
    disk = shutil.disk_usage(out.parent)
    if disk.used / disk.total >= .75 or disk.free < source.stat().st_size * 2 + 256 * 1024**2:
        raise SystemExit("Insufficient disk headroom for a review copy")
    first = measure(source)
    filt = ("loudnorm=I=-17:TP=-2.5:LRA=8"
            + "".join(":" + dest + "=" + str(float(first[src])) for dest, src in
                      (("measured_I","input_i"), ("measured_TP","input_tp"),
                       ("measured_LRA","input_lra"), ("measured_thresh","input_thresh"),
                       ("offset","target_offset")))
            + ":linear=true")
    try:
        ffmpeg(["-v", "error", "-n", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "copy", "-af", filt, "-ar", "48000", "-c:a", "aac",
                "-b:a", "160k", "-movflags", "+faststart", str(out)], 900)
        final = measure(out)
    except Exception:
        # Only this newly requested preview is eligible for cleanup.
        out.unlink(missing_ok=True)
        raise
    print(json.dumps({"mode": "review_only", "before": {"LUFS": first["input_i"], "dBTP": first["input_tp"]},
                      "after": {"LUFS": final["input_i"], "dBTP": final["input_tp"]},
                      "peak_check": "pass" if float(final["input_tp"]) <= -1 else "review_required",
                      "preview": str(out), "note": "Entire audio measured; no claim of improved pronunciation or new visuals."}, indent=2))


if __name__ == "__main__":
    main()
