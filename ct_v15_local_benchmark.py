#!/usr/bin/env python3
"""Offline SDXS benchmark; no downloads, paid APIs, queue or production changes."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from PIL import Image

HOME = Path.home() / "ct-ai"
PROMPT = ("Photorealistic cinematic film still of a single adult South Indian "
          "warrior in intricate golden armour, natural facial features, realistic "
          "skin, medium portrait, ancient palace, dramatic soft lighting, "
          "professional film photography, no text, no watermark")

def run(out):
    cli = HOME / "stable-diffusion.cpp/build/bin/sd-cli"
    model = HOME / "models/sdxs.safetensors"
    if not os.access(cli, os.X_OK) or not model.is_file():
        raise SystemExit("Existing local CLI or SDXS model not found")
    if shutil.disk_usage(HOME).free < 2 * 1024**3:
        raise SystemExit("Insufficient free disk space")
    if shutil.disk_usage(HOME).used / shutil.disk_usage(HOME).total >= .80:
        raise SystemExit("Disk protection: generation paused")
    out = out.resolve()
    if not out.is_relative_to(HOME.resolve() / "preview"):
        raise SystemExit("Output must be under ct-ai/preview")
    with (HOME / "image-test.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Local image engine busy; no second job started")
        out.mkdir(parents=True, exist_ok=False)
        rows = []
        for label, size, threads in (("quality512",512,2),("fast448",448,2),("baseline512",512,1)):
            image = out / (label + ".png")
            start = time.monotonic()
            row = {"name": label, "width": size, "height": size,
                   "threads": threads, "steps": 1, "seed": 786}
            try:
                with (out / (label + ".log")).open("w") as log:
                    result = subprocess.run(
                        [str(cli), "-m", str(model), "-p", PROMPT,
                         "-W", str(size), "-H", str(size), "--cfg-scale", "1",
                         "--steps", "1", "--seed", "786", "-t", str(threads),
                         "-o", str(image)], stdout=log, stderr=subprocess.STDOUT,
                        timeout=150, check=True)
                with Image.open(image, formats=("PNG",)) as im:
                    im.load()
                    if im.size != (size,size):
                        raise ValueError("Unexpected image dimensions")
                row["status"] = "decoded"
                row["file"] = image.name
            except (subprocess.SubprocessError, OSError, ValueError) as e:
                row["status"] = type(e).__name__
            row["seconds"] = round(time.monotonic()-start,2)
            row["under_60"] = row["status"] == "decoded" and row["seconds"] < 60
            rows.append(row)
            (out/"report.json").write_text(json.dumps(rows,indent=2)+"\n")
            print(json.dumps(row),flush=True)
        print("BENCHMARK COMPLETE; visual quality is not automatically approved.",flush=True)
        print("OUTPUT:",out,flush=True)

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    run(p.parse_args().out)
