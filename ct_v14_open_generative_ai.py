"""Exchange episode scenes with Open-Generative-AI and run its local image engine."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

STUDIO_URL = "https://muapi.ai/open-generative-ai"
SCENE_LIBRARY = Path("private/open_generative_ai")


def supports_chapter(url):
    from ct_v14_story_ingest import _safe_owned_chapter_url
    return bool(_safe_owned_chapter_url(url) and
                re.fullmatch(r"/(?:chapter/[^/]+|novel/[^/]+/.+?)/?", urlsplit(url).path))


def _chapter_key(url):
    from ct_episode_discovery import canonical_story
    if not supports_chapter(url):
        raise ValueError("Use the exact CartoonTamilan chapter link")
    return canonical_story(url)


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _scene_folder(key, library):
    return Path(library) / _digest(key)


def scene_brief(story_url, cues):
    return {"studio_url": STUDIO_URL, "chapter": _chapter_key(story_url),
            "scenes": [{"scene": i, "narration": line} for i, line in enumerate(cues, 1)]}


def _stage_export(source, stage):
    if source.suffix.lower() == ".mp4":
        staged = stage / "scene.mp4"
        shutil.copyfile(source, staged)
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
             "-select_streams", "V:0", "-show_entries", "stream=width,height:format=duration",
             "-of", "json", str(staged)], capture_output=True, check=True, timeout=60)
        facts = json.loads(result.stdout)
        streams = facts.get("streams", [])
        duration = float(facts.get("format", {}).get("duration", 0))
        if (not streams or min(streams[0].get("width", 0), streams[0].get("height", 0)) < 2
                or not math.isfinite(duration) or duration <= 0):
            raise ValueError("The MP4 needs a readable video track")
    else:
        from PIL import Image, ImageOps
        staged = stage / "scene.png"
        with Image.open(source, formats=("PNG", "JPEG", "WEBP")) as image:
            ImageOps.exif_transpose(image).convert("RGB").save(staged)
    with staged.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return staged, digest.hexdigest() + staged.suffix


def import_scenes(brief, files, *, library=SCENE_LIBRARY):
    """Register ordered downloads atomically. Readers can finish using a previous set."""
    key = _chapter_key(brief["chapter"])
    rows = brief["scenes"]
    if not files or len(files) > len(rows):
        raise ValueError("Supply one export per narration cue, starting at scene 1")
    folder = _scene_folder(key, library)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"chapter": key, "scenes": []}
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage = Path(temp)
        names = set()
        for index, (row, file) in enumerate(zip(rows, files), 1):
            if (not isinstance(row, dict) or row.get("scene") != index
                    or not isinstance(row.get("narration"), str) or not row["narration"].strip()):
                raise ValueError("The brief needs consecutive numbered narration cues")
            staged, name = _stage_export(Path(file), stage)
            if name in names:
                raise ValueError(f"Scene {index} repeats the same export")
            names.add(name)
            staged.replace(stage / name)
            manifest["scenes"].append({"cue_sha256": _digest(row["narration"]), "file": name})
        pointer = stage / "scenes.json"
        pointer.write_text(json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8")
        for name in names:
            (stage / name).replace(folder / name)
        pointer.replace(folder / "scenes.json")
    return {"chapter": key, "scenes_imported": len(files)}


def episode_scenes(story_url, cues, *, library=SCENE_LIBRARY):
    """Only select a registered scene for its original chapter and exact spoken cue."""
    if not Path(library).is_dir():
        return {}
    try:
        key = _chapter_key(story_url)
        folder = _scene_folder(key, library)
        manifest = json.loads((folder / "scenes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(manifest, dict) or manifest.get("chapter") != key:
        return {}
    rows = manifest.get("scenes")
    if not isinstance(rows, list):
        return {}
    matches = {}
    for i, (line, row) in enumerate(zip(cues, rows), 1):
        if not isinstance(row, dict) or row.get("cue_sha256") != _digest(line):
            continue
        name = row.get("file")
        if isinstance(name, str) and re.fullmatch(r"[0-9a-f]{64}\.(png|mp4)", name):
            file = folder / name
            if file.is_file() and not file.is_symlink():
                matches[i] = file.resolve()
    return matches


def _local_engine():
    app_data = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    if sys.platform == "darwin":
        app_data = Path.home() / "Library/Application Support"
    elif os.name == "nt":
        app_data = Path(os.getenv("APPDATA") or Path.home())
    data = Path(os.getenv("OPEN_GENERATIVE_AI_LOCAL_AI_DIR") or
                app_data / "open-generative-ai" / "local-ai").expanduser()
    binary = data / "bin" / ("sd-cli.exe" if os.name == "nt" else "sd-cli")
    configured_cli = os.getenv("CT_V14_STUDIO_SD_CLI")
    engine = shutil.which(os.path.expanduser(configured_cli)) if configured_cli else (
        shutil.which(str(binary)) or shutil.which("sd-cli"))
    model = Path(os.getenv("CT_V14_STUDIO_MODEL") or
                 data / "models" / "DreamShaper_8_pruned.safetensors").expanduser()
    return engine, model


def studio_status():
    engine, model = _local_engine()
    return {"studio_url": STUDIO_URL, "sd_cli_available": bool(engine),
            "model_available": model.is_file(), "cloud_generation_enabled": False}


def generate_local_scene(prompt, destination, *, seed):
    """Use the desktop Studio's sd.cpp engine, with no cloud fallback or downloads."""
    from PIL import Image
    cli, model = _local_engine()
    if not cli or not model.is_file():
        raise ValueError("Set CT_V14_STUDIO_SD_CLI and CT_V14_STUDIO_MODEL to installed local files")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        image = Path(temp) / "scene.png"
        env = os.environ.copy()
        if os.name != "nt":
            var = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
            env[var] = os.pathsep.join(filter(None, [str(Path(cli).resolve().parent), env.get(var)]))
        subprocess.run([cli, "-m", str(model.resolve()), "-p", prompt, "-o", str(image),
                        "--steps", "12", "-W", "512", "-H", "896", "--cfg-scale", "7.5",
                        "--seed", str(seed), "--sampling-method", "euler_a"],
                       env=env, check=True, timeout=900)
        with Image.open(image, formats=("PNG",)) as generated:
            generated.load()
            if min(generated.size) < 512:
                raise ValueError("Local studio engine returned an undersized image")
        image.replace(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    brief = commands.add_parser("brief", help="Print the chapter's numbered Tamil scene brief")
    brief.add_argument("chapter")
    register = commands.add_parser("import-scenes", help="Register reviewed Studio exports in cue order")
    register.add_argument("brief", type=Path)
    register.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "brief":
        from ct_v14_hourly_media import _chapter_text, _split_cues
        key = _chapter_key(args.chapter)
        result = scene_brief(key, _split_cues(_chapter_text(key), 105))
    elif args.command == "import-scenes":
        result = import_scenes(json.loads(args.brief.read_text(encoding="utf-8")), args.files)
    else:
        result = studio_status()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
