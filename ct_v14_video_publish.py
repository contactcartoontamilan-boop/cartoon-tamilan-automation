#!/usr/bin/env python3
"""V14 publishing adapters for generated Instagram Reels, Facebook Reels and YouTube Shorts.

Requires explicit per-channel gates and provider credentials. Ambiguous outcomes
are journaled as uncertain and are never retried automatically.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

from v12_story_reader import owned_story_url

CONFIRMATION = "PUBLISH_REVIEWED_POSTS"
JOURNAL = Path("data/ct_v14_video_publish_journal.sqlite3")
YOUTUBE_PLATFORMS = {"youtube_short", "youtube_full_episode"}
YOUTUBE_INVALID_GRANT = "YouTube OAuth refresh failed: HTTP 400 (invalid_grant)"


class YouTubeGrantError(RuntimeError):
    """Google rejected the refresh grant before an upload session existed."""


SOURCE_PLATFORMS = {
    "instagram_reel": "instagram_reels",
    "instagram_story": "instagram_stories",
    "facebook_reel": "facebook_reels",
    "youtube_short": "youtube_shorts",
    "youtube_full_episode": "youtube_full_episode",
}
ENABLE_FLAGS = {
    "instagram_reel": "CT_V14_ENABLE_INSTAGRAM_REELS",
    "instagram_story": "CT_V14_ENABLE_INSTAGRAM_STORIES",
    "facebook_reel": "CT_V14_ENABLE_FACEBOOK_REELS",
    "youtube_short": "CT_V14_ENABLE_YOUTUBE_SHORTS",
    "youtube_full_episode": "CT_V14_ENABLE_YOUTUBE_LONG_VIDEO",
}


def _json_file(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def _load_video(outdir: str | Path, platform: str, story_url: str) -> dict:
    if platform not in SOURCE_PLATFORMS:
        raise ValueError("Choose instagram_reel, instagram_story, facebook_reel, youtube_short or youtube_full_episode")
    if not owned_story_url(story_url):
        raise PermissionError("Only CartoonTamilan story videos can be published")
    root = Path(outdir).resolve()
    queue = _json_file(root / "social_queue.json")
    preview = _json_file(root / "image_post_preview.json")
    if (queue.get("published") is not False or queue.get("live_publishing") is not False
            or preview.get("published") is not False
            or preview.get("live_publishing") is not False):
        raise PermissionError("Only unpublished V14 video drafts can be published")
    source_platform = SOURCE_PLATFORMS[platform]
    matches = [
        item for item in queue.get("reel_short_requirements", [])
        if isinstance(item, dict) and item.get("platform") == source_platform
        and item.get("story_url") == story_url
    ]
    if len(matches) != 1:
        raise ValueError("Expected exactly one queued video for this platform and story")
    draft = matches[0]
    if draft.get("published") is not False or draft.get("status") != "draft_video_ready_review":
        raise PermissionError("Video is not an unpublished ready draft")
    relative = draft.get("video_file")
    if not isinstance(relative, str) or not relative:
        raise ValueError("Video file is missing")
    video = (root / relative).resolve()
    if not video.is_relative_to(root) or not video.is_file() or video.suffix.lower() != ".mp4":
        raise ValueError("Video must be an MP4 inside the queue directory")
    if video.stat().st_size < 1024 or video.stat().st_size > 512 * 1024 * 1024:
        raise ValueError("MP4 must be between 1 KB and 512 MB")
    with video.open("rb") as stream:
        header = stream.read(12)
    if len(header) < 12 or header[4:8] != b"ftyp":
        raise ValueError("Video does not have a valid MP4 container header")
    digest_builder = hashlib.sha256()
    with video.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest_builder.update(chunk)
    digest = digest_builder.hexdigest()
    expected = draft.get("video_sha256")
    if expected and digest != expected:
        raise PermissionError("Video changed after queue creation")
    title = str(draft.get("story_title") or "").strip()
    if not title:
        raise ValueError("Story title is missing")
    image_drafts = [
        item for item in queue.get("image_post_queue", [])
        if isinstance(item, dict) and item.get("story_url") == story_url
    ]
    preferred = "instagram" if platform == "instagram_reel" else "facebook"
    matching = next((item for item in image_drafts if item.get("platform") == preferred), None)
    caption = str(draft.get("caption") or
                   (matching.get("caption") if matching else "")).strip()
    if not caption and platform == "youtube_short":
        caption = f"{title} | Cartoon Tamilan\n\nRead the original Tamil story: {story_url}\n#Shorts #TamilStories #CartoonTamilan"
    elif not caption:
        caption = f"{title}\n\nRead the original Tamil story: {story_url}\n#CartoonTamilan #TamilStories"
    draft_id = hashlib.sha256(
        (platform + "\n" + story_url + "\n" + digest + "\n" + caption).encode("utf-8")
    ).hexdigest()[:24]
    return {
        "id": draft_id, "platform": platform, "source_platform": source_platform,
        "story_url": story_url, "story_title": title, "caption": caption,
        "series_title": str(draft.get("series_title") or title),
        "episode_number": draft.get("episode_number"),
        "youtube_title": str(draft.get("youtube_title") or title),
        "video_file": str(video), "video_sha256": digest,
        "is_ai_generated": True,
    }


def _require_live(item: dict, confirm: str | None) -> None:
    if confirm != CONFIRMATION:
        raise PermissionError("Explicit live-publish confirmation is required")
    if os.getenv("CT_V14_LIVE_PUBLISH") != "YES_I_APPROVE_V14":
        raise PermissionError("CT_V14_LIVE_PUBLISH live gate is disabled")
    if os.getenv("DRY_RUN", "true").strip().lower() != "false":
        raise PermissionError("DRY_RUN=false is required")
    flag = ENABLE_FLAGS[item["platform"]]
    if os.getenv(flag, "").strip().lower() != "true":
        raise PermissionError(flag + "=true is required")
    if item["platform"] in ("instagram_reel", "instagram_story", "facebook_reel"):
        required = ("META_PAGE_ACCESS_TOKEN",)
        if item["platform"] in ("instagram_reel", "instagram_story"):
            required += ("INSTAGRAM_USER_ID", "PUBLIC_MEDIA_DIR", "PUBLIC_MEDIA_BASE_URL")
        else:
            required += ("META_PAGE_ID",)
        missing = [name for name in required if not os.getenv(name, "").strip()]
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))
    else:
        required = ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
        missing = [name for name in required if not os.getenv(name, "").strip()]
        if missing:
            raise ValueError("Missing environment variables: " + ", ".join(missing))


def _provider_error(data: dict) -> str:
    """Return a short provider diagnostic without exposing request credentials."""
    error = data.get("error")
    if isinstance(error, dict):
        parts = []
        for key in ("type", "code", "error_subcode", "message", "fbtrace_id"):
            value = error.get(key)
            if value not in (None, ""):
                parts.append(f"{key}={str(value)[:180]}")
        blame = error.get("error_data") or {}
        if isinstance(blame, dict):
            fields = set(re.findall(r"\b(?:title|description|video_state|video_id|is_ai_generated|upload_phase)\b",
                                    str(blame.get("blame_field_specs", ""))))
            if fields:
                parts.append("fields=" + ",".join(sorted(fields)))
        return "; ".join(parts)
    if isinstance(error, str):
        return error[:300]
    return ""


def _meta_response(response: requests.Response) -> dict:
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("Meta returned invalid JSON") from exc
    if not response.ok or not isinstance(data, dict) or "error" in data:
        detail = _provider_error(data) if isinstance(data, dict) else ""
        suffix = f"; {detail}" if detail else ""
        raise RuntimeError(
            f"Meta video publishing failed: HTTP {response.status_code}{suffix}"
        )
    return data


def _publish_video_media_url(item: dict) -> str:
    """Copy an MP4 to the configured public host and verify its served type."""
    media_dir = os.getenv("PUBLIC_MEDIA_DIR", "").strip()
    media_base = os.getenv("PUBLIC_MEDIA_BASE_URL", "").strip().rstrip("/")
    parsed = urlsplit(media_base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or not media_dir):
        raise ValueError("Configure PUBLIC_MEDIA_DIR and a public HTTPS media base URL")
    source = Path(item["video_file"])
    if not source.is_file():
        raise FileNotFoundError(str(source))
    digest = item["video_sha256"]
    name = "ct_" + digest[:24] + ".mp4"
    destination_dir = Path(media_dir).expanduser()
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / name
    if not destination.exists() or destination.stat().st_size != source.stat().st_size:
        with tempfile.TemporaryDirectory(dir=destination_dir) as tmp:
            staged = Path(tmp) / name
            shutil.copy2(source, staged)
            staged.replace(destination)
    public_url = media_base + "/" + quote(name, safe="")
    response = requests.head(public_url, timeout=(10, 30), allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError("Public MP4 URL did not return HTTP 200")
    if not response.headers.get("content-type", "").lower().split(";", 1)[0].strip() == "video/mp4":
        raise RuntimeError("Public media host must serve MP4 as video/mp4")
    return public_url


def _publish_instagram_video(item: dict, media_type: str) -> dict:
    from social.instagram import (
        create_reel_container, wait_until_container_ready, publish_container,
    )
    media_url = _publish_video_media_url(item)
    parsed = urlsplit(media_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Instagram video must be reachable at a public HTTPS URL")
    if media_type == "REELS":
        cover = {"thumb_offset": item["thumb_offset"]} if "thumb_offset" in item else {}
        container = create_reel_container(media_url, item["caption"], share_to_feed=True, **cover)
    else:
        version = os.getenv("META_GRAPH_VERSION", "v26.0").strip()
        response = requests.post(
            f"https://graph.facebook.com/{version}/{os.environ['INSTAGRAM_USER_ID']}/media",
            data={"media_type": "STORIES", "video_url": media_url,
                  "access_token": os.environ["META_PAGE_ACCESS_TOKEN"]},
            timeout=(10, 90),
        )
        container = _meta_response(response)
    container_id = str(container.get("id", ""))
    if not container_id:
        raise RuntimeError("Instagram did not return a video container ID")
    wait_until_container_ready(container_id, timeout_seconds=600, poll_seconds=10)
    result = publish_container(container_id)
    if not result.get("id"):
        raise RuntimeError("Instagram did not confirm the published video ID")
    return result


def _publish_instagram_reel(item: dict) -> dict:
    return _publish_instagram_video(item, "REELS")


def _publish_instagram_story(item: dict) -> dict:
    return _publish_instagram_video(item, "STORIES")


def _duration(path):
    return float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path)], text=True, timeout=30).strip())


def _require_audio(path):
    tracks = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=codec_name", "-of", "csv=p=0", str(path)], text=True, timeout=30)
    if tracks.strip() != "aac":
        raise ValueError("Episode video requires an AAC audio track")


@contextmanager
def _facebook_reel_file(source):
    """Fit the Page Reels endpoint's 90s limit without splitting a Tamil cue or the outro."""
    source = Path(source)
    duration = _duration(source)
    if 3 <= duration <= 90:
        yield source
        return
    if not 90 < duration <= 181:
        raise ValueError("Unexpected duration for the Facebook Reel master")
    subtitles = source.with_name("subtitles.srt")
    from ct_v14_episode_cards import sentence_end
    starts, captions = [], []
    for block in re.split(r"\n\s*\n", subtitles.read_text(encoding="utf-8").strip()):
        match = re.search(r"(?m)^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> ", block)
        if not match:
            raise ValueError("Invalid Reel narration timing")
        h, m, s, ms = map(int, match.groups())
        starts.append(h*3600+m*60+s+ms/1000)
        captions.append(" ".join(block.splitlines()[2:]))
    if len(starts) < 3 or starts != sorted(set(starts)) or starts[0] != 0 or starts[-1] >= duration:
        raise ValueError("Missing usable Reel narration timings")
    outro = starts[-1]
    boundary = max((t for i,t in enumerate(starts[1:-1]) if sentence_end(captions[i])
                    and 60 <= t + duration - outro <= 89.8), default=None)
    if boundary is None:
        raise ValueError("No complete Facebook Reel excerpt between 60 and 90 seconds")
    cuts = (f"[0:v]trim=end={boundary},setpts=PTS-STARTPTS[v1];"
            f"[0:a]atrim=end={boundary},asetpts=PTS-STARTPTS[a1];"
            f"[0:v]trim=start={outro},setpts=PTS-STARTPTS[v2];"
            f"[0:a]atrim=start={outro},asetpts=PTS-STARTPTS[a2];"
            "[v1][a1][v2][a2]concat=n=2:v=1:a=1[v][a]")
    with tempfile.TemporaryDirectory(prefix="ct-fb-reel-") as tmp:
        target = Path(tmp) / "reel.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source),
                        "-filter_complex_threads", "2", "-filter_complex", cuts,
                        "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
                        "-threads", "2", "-preset", "veryfast", "-r", "24", "-g", "48",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                        "-ac", "2", "-ar", "48000", "-movflags", "+faststart", str(target)],
                       check=True, timeout=600)
        if not 60 <= _duration(target) <= 90:
            raise ValueError("Facebook Reel length check failed")
        yield target


class VideoPreparationError(RuntimeError):
    """The corrected local media could not be prepared before sending."""


def _corrected_facebook_master(folder, item):
    """Render only the rejected episode from its original artwork and full transcript."""
    import fcntl
    from ct_v14_episode_cards import REEL_OUTRO
    from ct_v14_hourly_media import _episode_reel

    root = Path(folder).resolve()
    long_video = _load_video(root, "youtube_full_episode", item["story_url"])
    transcript = Path(long_video["video_file"]).with_name("subtitles.srt")
    blocks = re.split(r"\n\s*\n", transcript.read_text(encoding="utf-8").strip())
    chapter = " ".join(" ".join(block.splitlines()[2:]) for block in blocks[1:]).strip()
    preview = _json_file(root / "image_post_preview.json")
    source = []
    for relative in preview.get("story_manifests", []):
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Episode manifest outside scheduled batch")
        manifest = _json_file(path)
        if manifest["story"]["link"] == item["story_url"]:
            artwork = (path.parent / manifest["source_artwork"]).resolve()
            if not artwork.is_relative_to(root) or not artwork.is_file():
                raise ValueError("Missing episode cover")
            source.append((manifest["story"], artwork, path.parent / "scenes"))
    if len(source) != 1 or len(chapter) < 120:
        raise ValueError("Missing original episode for the corrected Reel")
    story, artwork, scenes = source[0]
    folder = root / "corrected_facebook" / item["video_sha256"]
    folder.mkdir(parents=True, exist_ok=True)
    master = folder / "reel.mp4"
    with (folder / "render.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not master.is_file():
            _episode_reel(story, artwork, folder, 85, scenes, narration_text=chapter, output_name=master.name)
        _require_audio(master)
        if REEL_OUTRO not in master.with_name("subtitles.srt").read_text(encoding="utf-8"):
            raise ValueError("Missing Facebook episode outro")
        return master


def _publish_facebook_reel(item: dict, before_finish=None) -> dict:
    with _facebook_reel_file(item["video_file"]) as source:
        return _upload_facebook_reel(item, source, before_finish)


def _upload_facebook_reel(item, source, before_finish):
    page_id = os.environ["META_PAGE_ID"]
    token = os.environ["META_PAGE_ACCESS_TOKEN"]
    version = os.getenv("META_GRAPH_VERSION", "v26.0").strip()
    graph = f"https://graph.facebook.com/{version}"
    path = f"{graph}/{page_id}/video_reels"
    size = source.stat().st_size
    started = _meta_response(requests.post(
        path, data={"upload_phase": "start", "access_token": token},
        timeout=(10, 60),
    ))
    video_id = str(started.get("video_id") or "")
    upload_url = str(started.get("upload_url") or "")
    parsed = urlsplit(upload_url)
    if not video_id.isdigit() or parsed.scheme != "https" or not parsed.hostname:
        raise RuntimeError("Facebook returned an invalid Reel upload session")
    if not (parsed.hostname == "facebook.com" or parsed.hostname.endswith(".facebook.com")):
        raise RuntimeError("Facebook returned an unrecognized Reel upload host")
    with source.open("rb") as stream:
        uploaded = requests.post(
            upload_url,
            headers={
                "Authorization": "OAuth " + token,
                "offset": "0",
                "file_size": str(size),
                "Content-Type": "application/octet-stream",
            },
            data=stream, timeout=(15, 600),
        )
    try:
        uploaded_data = uploaded.json()
    except ValueError as exc:
        raise RuntimeError("Facebook Reel upload returned invalid JSON") from exc
    if not uploaded.ok or uploaded_data.get("success") is not True:
        detail = _provider_error(uploaded_data)
        suffix = f"; {detail}" if detail else ""
        raise RuntimeError(
            f"Facebook Reel video upload failed: HTTP {uploaded.status_code}{suffix}"
        )
    if before_finish:
        before_finish(video_id)
    return _finish_facebook_reel(video_id, item["caption"], title=item["story_title"][:100])


def _finish_facebook_reel(video_id, caption, *, title=None):
    version = os.getenv("META_GRAPH_VERSION", "v26.0").strip()
    path = f"https://graph.facebook.com/{version}/{os.environ['META_PAGE_ID']}/video_reels"
    args = {"upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
            "description": caption, "is_ai_generated": "true", "access_token": os.environ["META_PAGE_ACCESS_TOKEN"]}
    if title:
        args["title"] = title
    finished = _meta_response(requests.post(path, data=args, timeout=(10, 120)))
    if finished.get("success") is not True:
        raise RuntimeError("Facebook did not confirm the published Reel")
    # Meta accepted the upload. Encoding and publication continue asynchronously.
    return {"id": video_id, "processing": True}


def _facebook_upload_phases(video_id):
    if not str(video_id).isdigit():
        raise ValueError("Missing Facebook video ID")
    version = os.getenv("META_GRAPH_VERSION", "v26.0").strip()
    data = _meta_response(requests.get(
        f"https://graph.facebook.com/{version}/{video_id}", params={"fields": "status"},
        headers={"Authorization": "Bearer " + os.environ["META_PAGE_ACCESS_TOKEN"]},
        timeout=(10, 30)))
    return data.get("status") or {}


def _facebook_reel_status(video_id):
    state = _facebook_upload_phases(video_id)
    phases = [state.get(k) or {} for k in ("uploading_phase", "processing_phase", "publishing_phase")]
    if state.get("video_status") == "error" or any(p.get("status") in {"failed", "error"} for p in phases):
        return "uncertain"
    publish = phases[-1]
    if publish.get("publish_status") == "error":
        return "uncertain"
    if publish.get("publish_status") == "published" or (
            not publish.get("publish_status") and publish.get("status") in {"complete", "completed"}):
        return "published"
    return "processing"


def refresh_youtube_credentials(credentials) -> dict:
    response = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": credentials["YOUTUBE_CLIENT_ID"],
            "client_secret": credentials["YOUTUBE_CLIENT_SECRET"],
            "refresh_token": credentials["YOUTUBE_REFRESH_TOKEN"],
            "grant_type": "refresh_token",
        },
        timeout=(10, 45), allow_redirects=False,
    )
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("YouTube OAuth returned invalid JSON") from exc
    token = data.get("access_token") if isinstance(data, dict) else None
    if not response.ok or not token:
        reason = data.get("error") if isinstance(data, dict) else None
        reason = reason if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,60}", reason) else "unknown"
        if response.status_code == 400 and reason == "invalid_grant":
            raise YouTubeGrantError(YOUTUBE_INVALID_GRANT)
        raise RuntimeError(f"YouTube OAuth refresh failed: HTTP {response.status_code} ({reason})")
    return data


def _youtube_access_token() -> str:
    return str(refresh_youtube_credentials(os.environ)["access_token"])


def _youtube_resource(item):
    status = item.get("status") or {}
    snippet = item.get("snippet") or {}
    upload, privacy = status.get("uploadStatus"), status.get("privacyStatus")
    if upload in {"failed", "rejected", "deleted"}:
        state = upload
    elif privacy in {"private", "unlisted"}:
        state = "scheduled" if privacy == "private" and status.get("publishAt") else privacy
    elif upload == "processed" and privacy == "public":
        state = "published"
    else:
        state = "processing" if upload == "uploaded" else "unverified"
    result = {"state": state, "upload": upload, "privacy": privacy}
    reason = status.get("rejectionReason") or status.get("failureReason")
    if reason and re.fullmatch(r"[A-Za-z0-9_]{1,60}", str(reason)):
        result["reason"] = reason
    for key in ("channelId", "channelTitle"):
        if snippet.get(key):
            result[key] = snippet[key]
    return result


def _public_youtube_status(ids, reason):
    """Use public YouTube links and the channel's published feed under upload-only consent."""
    from xml.etree import ElementTree
    from bs4 import BeautifulSoup

    results = {v: {"state": "unverified", "owner_lookup": reason} for v in ids}
    channel_id = os.getenv("YOUTUBE_CHANNEL_ID", "").strip()
    channel_name = None
    try:
        for v in ids[:2]:
            response = requests.get("https://www.youtube.com/oembed",
                                    params={"url": "https://www.youtube.com/watch?v=" + v, "format": "json"},
                                    timeout=(5, 12))
            if not response.ok:
                results[v]["public_lookup_http"] = response.status_code
                continue
            info = response.json()
            if info.get("type") != "video" or not info.get("author_name"):
                continue
            channel_name = info["author_name"]
            results[v].update(state="link_accessible", channelTitle=channel_name)
            author = urlsplit(info.get("author_url") or "")
            if author.hostname not in {"youtube.com", "www.youtube.com"} or author.scheme != "https":
                continue
            if re.fullmatch(r"/channel/UC[\w-]{22}/?", author.path, flags=re.ASCII):
                channel_id = author.path.strip("/").split("/")[-1]
            elif not re.fullmatch(r"UC[\w-]{22}", channel_id, flags=re.ASCII) and author.path.startswith("/@"):
                # The public channel page advertises its Atom feed.
                page = requests.get("https://www.youtube.com" + author.path,
                                    timeout=(5, 12), allow_redirects=False)
                if page.ok:
                    html = BeautifulSoup(page.text, "html.parser")
                    atom = html.select_one('link[type="application/rss+xml"]')
                    match = re.search(r"[?&]channel_id=(UC[A-Za-z0-9_-]{22})(?:&|$)",
                                      atom.get("href", "") if atom else "")
                    if not match:
                        canonical = html.select_one('link[rel="canonical"]')
                        match = re.search(r"/channel/(UC[A-Za-z0-9_-]{22})(?:/|$)",
                                          canonical.get("href", "") if canonical else "")
                    if match:
                        channel_id = match.group(1)
            if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id):
                break
        if not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id):
            return results
        response = requests.get("https://www.youtube.com/feeds/videos.xml",
                                params={"channel_id": channel_id}, timeout=(5, 12))
        response.raise_for_status()
        ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
        feed = ElementTree.fromstring(response.content)
        for entry in feed.findall("a:entry", ns):
            v = entry.findtext("yt:videoId", namespaces=ns)
            if v in results and entry.findtext("yt:channelId", namespaces=ns) == channel_id:
                results[v].update(state="published", privacy="public", evidence="public_channel_feed",
                                  channelId=channel_id, channelTitle=entry.findtext("a:author/a:name", namespaces=ns)
                                  or channel_name)
    except (requests.RequestException, ValueError, TypeError, ElementTree.ParseError):
        pass  # Missing from a public lookup does not establish a video's privacy.
    return results


def youtube_visibility(video_ids):
    """Check known uploads by ID without changing any video or exposing credentials."""
    ids = list(dict.fromkeys(v for v in video_ids if re.fullmatch(r"[A-Za-z0-9_-]{11}", str(v or ""))))
    if not ids:
        return {}
    if len(ids) > 50:
        raise ValueError("YouTube accepts at most 50 IDs per status request")
    try:
        token = _youtube_access_token()
        response = requests.get("https://www.googleapis.com/youtube/v3/videos",
                                headers={"Authorization": "Bearer " + token},
                                params={"part": "snippet,status", "id": ",".join(ids),
                                        "fields": "items(id,snippet(channelId,channelTitle),status)"},
                                timeout=(10, 30))
        data = response.json()
        if not response.ok:
            errors = (data.get("error") or {}).get("errors") or [{}]
            code = str(errors[0].get("reason") or "")
            reason = code if re.fullmatch(r"[A-Za-z_]{1,60}", code) else "api_error"
            if response.status_code == 403 and reason in {"insufficientPermissions", "forbidden"}:
                return _public_youtube_status(ids, reason)
            return {v: {"state": "lookup_failed", "http": response.status_code, "reason": reason} for v in ids}
        found = {entry["id"]: _youtube_resource(entry) for entry in data["items"] if entry.get("id") in ids}
        return {v: found.get(v, {"state": "not_returned"}) for v in ids}
    except (KeyError, TypeError, ValueError, RuntimeError, requests.RequestException) as exc:
        if isinstance(exc, RuntimeError) and str(exc).startswith("YouTube OAuth refresh failed:"):
            reason = str(exc)
        else:
            reason = type(exc).__name__
        return {v: {"state": "lookup_failed", "reason": reason} for v in ids}


def _publish_youtube_video(item: dict, *, is_short: bool) -> dict:
    token = _youtube_access_token()
    path = Path(item["video_file"])
    size = path.stat().st_size
    from ct_v15_editorial import tags, video_title
    title = (video_title(item.get("series_title"), item.get("story_title"), item.get("episode_number"), short=is_short)
             if item.get("episode_number") and item.get("series_title") else item.get("youtube_title", item["story_title"])[:100])
    metadata = {
        "snippet": {
            "title": title,
            "description": item["caption"][:5000],
            "tags": item.get("youtube_tags") or tags(item.get("series_title"), item.get("story_title"),
                                                      item.get("episode_number"), short=is_short),
            "categoryId": "24",
            "defaultLanguage": "ta",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    session = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos",
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": "video/mp4",
        },
        json=metadata, timeout=(10, 60),
    )
    location = session.headers.get("Location", "")
    parsed = urlsplit(location)
    if not session.ok or parsed.scheme != "https" or parsed.hostname not in (
        "www.googleapis.com", "youtube.googleapis.com"
    ):
        raise RuntimeError("YouTube did not return a valid resumable upload URL")
    with path.open("rb") as stream:
        uploaded = requests.put(
            location,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "video/mp4",
                "Content-Length": str(size),
            },
            data=stream, timeout=(15, 900),
        )
    try:
        data = uploaded.json()
    except ValueError as exc:
        raise RuntimeError("YouTube upload returned invalid JSON") from exc
    video_id = str(data.get("id") or "") if isinstance(data, dict) else ""
    if not uploaded.ok or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RuntimeError("YouTube did not confirm the uploaded video: HTTP " + str(uploaded.status_code))
    check = _youtube_resource(data)
    return {"id": video_id, "processing": check["state"] != "published", "youtube_status": check}


def _connect(path: str | Path) -> sqlite3.Connection:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(file, timeout=30)
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("""CREATE TABLE IF NOT EXISTS deliveries (
        platform TEXT NOT NULL, draft_id TEXT NOT NULL, story_url TEXT NOT NULL,
        status TEXT NOT NULL, remote_id TEXT, attempted_at TEXT NOT NULL,
        error TEXT,
        PRIMARY KEY (platform, draft_id)
    )""")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(deliveries)")}
    if "duration_retry" not in columns:
        connection.execute("ALTER TABLE deliveries ADD COLUMN duration_retry INTEGER NOT NULL DEFAULT 0")
    if "finish_retried" not in columns:
        connection.execute("ALTER TABLE deliveries ADD COLUMN finish_retried INTEGER NOT NULL DEFAULT 0")
    if "error" not in columns:
        connection.execute("ALTER TABLE deliveries ADD COLUMN error TEXT")
    connection.commit()
    return connection


def _episode_caption(item, journal):
    """Link only to a confirmed full YouTube reading of this specific chapter."""
    caption = item.get("caption") or ""
    if item["platform"] not in {"instagram_reel", "facebook_reel", "youtube_short"}:
        return caption
    receipt = journal.execute(
        "SELECT remote_id FROM deliveries WHERE platform='youtube_full_episode' "
        "AND story_url=? AND status='published' ORDER BY attempted_at DESC LIMIT 1",
        (item["story_url"],)).fetchone()
    if not receipt or not re.fullmatch(r"[A-Za-z0-9_-]{11}", str(receipt[0] or "")):
        return caption
    link = "https://www.youtube.com/watch?v=" + receipt[0]
    return caption if link in caption else caption.rstrip() + "\n\nமுழு எபிசோடு · YouTube\n" + link


def facebook_resume_caption(item, journal):
    from ct_v14_episode_cards import REEL_DESCRIPTION, readable
    title = readable(item.get("story_title")) or "Cartoon Tamilan"
    return _episode_caption(dict(item, caption=title[:120] + "\n\n" + REEL_DESCRIPTION), journal)


def _publish(item: dict) -> dict:
    if item["platform"] == "instagram_reel":
        return _publish_instagram_reel(item)
    if item["platform"] == "instagram_story":
        return _publish_instagram_story(item)
    if item["platform"] == "facebook_reel":
        return _publish_facebook_reel(item)
    if item["platform"] == "youtube_short":
        return _publish_youtube_video(item, is_short=True)
    if item["platform"] == "youtube_full_episode":
        return _publish_youtube_video(item, is_short=False)
    raise ValueError("Unsupported video platform")


def run(outdir: str | Path = "output/v14/image_posts", *,
        platform: str, story_url: str, live: bool = False,
        confirm: str | None = None, journal: str | Path = JOURNAL,
        sender=None, delivery_cycle: int = 0, expected_digest=None,
        episode_once: bool = False) -> dict:
    item = _load_video(outdir, platform, story_url)
    if expected_digest and item["video_sha256"] != expected_digest:
        raise ValueError("Scheduled video differs from the verified draft")
    if delivery_cycle > 0:
        item["caption"] = item["caption"].rstrip() + "\n\n" + "இந்தக் கதையை மீண்டும் பாருங்கள்!"
        item["id"] = hashlib.sha256(
            (item["id"] + "\nrepost-cycle:" + str(delivery_cycle)).encode("utf-8")
        ).hexdigest()[:24]
    if not live:
        return {"status": "dry_run_only", "published": False,
                "platform": platform, "story_url": story_url}
    return publish_verified_video(item, confirm=confirm, journal=journal, sender=sender,
                                  outdir=outdir, episode_once=episode_once, expected_digest=expected_digest)


def publish_verified_video(item, *, confirm, journal, sender=None, outdir=None,
                           episode_once=False, expected_digest=None, expected_remote_id=None):
    """Send a prepared item using the platform adapter and its durable delivery journal."""
    platform, story_url = item["platform"], item["story_url"]
    _require_live(item, confirm)
    connection = _connect(journal)
    try:
        connection.execute("BEGIN IMMEDIATE")
        prior = connection.execute(
            "SELECT status,remote_id,error,draft_id FROM deliveries WHERE platform=? AND draft_id=?",
            (platform, item["id"]),
        ).fetchone()
        if expected_remote_id is not None and (not prior or not expected_remote_id or prior[1] != expected_remote_id):
            return {"status": "needs_reconciliation", "published": False, "platform": platform,
                    "remote_id": expected_remote_id or None, "error": "Saved remote video ID differs from the delivery journal"}
        if episode_once and prior is None:
            from ct_episode_discovery import canonical_story
            target = canonical_story(story_url)
            attempts = connection.execute(
                "SELECT story_url,status,remote_id,error,draft_id FROM deliveries WHERE platform=? "
                "ORDER BY CASE status WHEN 'published' THEN 0 ELSE 1 END", (platform,))
            prior = next((row[1:] for row in attempts if canonical_story(row[0]) == target), None)
        recover = bool(prior and episode_once and expected_digest and platform == "facebook_reel"
                       and prior[0] == "retry_shortened" and prior[1] is None and prior[3] == item["id"])
        resume = bool(prior and episode_once and expected_digest and platform == "facebook_reel"
                      and prior[0] == "finish_pending" and str(prior[1] or "").isdigit() and prior[3] == item["id"])
        auth_retry = (prior and platform in YOUTUBE_PLATFORMS and prior[3] == item["id"]
                      and prior[1] is None and prior[2] == YOUTUBE_INVALID_GRANT
                      and prior[0] in {"uncertain", "preflight_wait"})
        if prior and not recover and not resume and not auth_retry:
            connection.commit()
            if platform in {"youtube_short", "youtube_full_episode"} and prior[0] == "processing":
                check = youtube_visibility([prior[1]]).get(prior[1], {"state": "unverified"})
                confirmed = check["state"] == "published"
                rejected = check["state"] in {"failed", "rejected", "deleted"}
                if confirmed or rejected:
                    state = "published" if confirmed else "uncertain"
                    connection.execute(
                        "UPDATE deliveries SET status=?,error=? WHERE platform=? AND draft_id=? AND status='processing'",
                        (state, None if confirmed else json.dumps(check), platform, prior[3]))
                    connection.commit()
                return {"status": "completed" if confirmed else ("needs_reconciliation" if rejected else "processing"),
                        "published": confirmed, "platform": platform, "remote_id": prior[1], "youtube_status": check}
            if platform == "facebook_reel" and prior[0] == "processing":
                try:
                    state = _facebook_reel_status(prior[1])
                except (requests.RequestException, RuntimeError, ValueError) as exc:
                    return {"status": "processing", "published": False, "platform": platform,
                            "remote_id": prior[1], "error_type": type(exc).__name__}
                if state != "processing":
                    connection.execute(
                        "UPDATE deliveries SET status=? WHERE platform=? AND draft_id=? AND status='processing'",
                        (state, platform, prior[3]))
                    connection.commit()
                return {"status": {"published": "completed", "uncertain": "needs_reconciliation"}.get(state, state),
                        "published": state == "published", "platform": platform, "remote_id": prior[1]}
            return {"status": "already_attempted", "published": prior[0] == "published",
                    "platform": platform, "remote_id": prior[1], "error": prior[2],
                    "retry_safe": False}
        if recover and sender is None:
            connection.commit()
            try:
                corrected = _corrected_facebook_master(outdir, item)
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                raise VideoPreparationError(type(exc).__name__) from exc
            from ct_v14_episode_cards import REEL_DESCRIPTION
            item = dict(item, video_file=str(corrected), caption=item["caption"]+"\n\n"+REEL_DESCRIPTION)
            connection.execute("BEGIN IMMEDIATE")
        item["caption"] = _episode_caption(item, connection)
        if sender is None and not resume:
            _require_audio(item["video_file"])
        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).isoformat()
        if resume:
            claimed = connection.execute(
                "UPDATE deliveries SET status='processing',finish_retried=1 "
                "WHERE platform=? AND draft_id=? AND remote_id=? AND status='finish_pending' AND finish_retried=0",
                (platform,item["id"],prior[1]))
            if claimed.rowcount != 1:
                raise ValueError("Saved Reel finish was already claimed")
        elif auth_retry:
            connection.execute("UPDATE deliveries SET status='inflight',attempted_at=?,error=NULL "
                               "WHERE platform=? AND draft_id=? AND remote_id IS NULL",
                               (stamp, platform, item["id"]))
        elif recover:
            updated = connection.execute(
                "UPDATE deliveries SET status='inflight',attempted_at=? "
                "WHERE platform=? AND draft_id=? AND status='retry_shortened' AND duration_retry=1",
                (stamp, platform, item["id"]))
            if updated.rowcount != 1:
                raise ValueError("No verified Facebook duration correction is available")
        else:
            connection.execute(
                "INSERT INTO deliveries(platform,draft_id,story_url,status,remote_id,attempted_at) "
                "VALUES (?,?,?,'inflight',NULL,?)", (platform,item["id"],story_url,stamp))
        connection.commit()
        finish_id = prior[1] if resume else None

        def save_session(video_id):
            nonlocal finish_id
            connection.execute("UPDATE deliveries SET status='processing',remote_id=? "
                               "WHERE platform=? AND draft_id=?",
                               (video_id, platform, item["id"]))
            connection.commit()
            finish_id = video_id

        try:
            if resume:
                phases = _facebook_upload_phases(finish_id)
                if ((phases.get("uploading_phase") or {}).get("status") in {"complete", "completed"}
                        and (phases.get("processing_phase") or {}).get("status") == "not_started"
                        and (phases.get("publishing_phase") or {}).get("status") == "not_started"):
                    result = _finish_facebook_reel(finish_id, facebook_resume_caption(item, connection))
                else:
                    result = {"id": finish_id, "processing": True}
            elif platform == "facebook_reel" and sender is None:
                result = _publish_facebook_reel(item, before_finish=save_session)
            else:
                result = (sender or _publish)(item)
            remote_id = str(result.get("id") or "")
            if not remote_id:
                raise RuntimeError("Platform returned no confirmed publication ID")
            state = "processing" if result.get("processing") is True else "published"
            connection.execute(
                """UPDATE deliveries SET status=?,remote_id=?,error=NULL
                   WHERE platform=? AND draft_id=?""",
                (state, remote_id, platform, item["id"]),
            )
            connection.commit()
            return {"status": "processing" if state == "processing" else "completed",
                    "published": state == "published", "platform": platform, "remote_id": remote_id,
                    **({"submitted_sha256": item["video_sha256"]} if item.get("video_sha256") and not resume else {}),
                    **({"youtube_status": result["youtube_status"]} if "youtube_status" in result else {})}
        except YouTubeGrantError as exc:
            connection.execute("UPDATE deliveries SET status='preflight_wait',error=? "
                               "WHERE platform=? AND draft_id=? AND remote_id IS NULL",
                               (str(exc), platform, item["id"]))
            connection.commit()
            return {"status": "preflight_wait", "stage": "youtube_oauth", "platform": platform,
                    "published": False, "remote_id": None, "error": str(exc), "retry_safe": True}
        except Exception as exc:
            if finish_id and isinstance(exc, requests.RequestException):
                # The finish request may have reached Meta. Poll this same ID.
                return {"status": "processing", "published": False, "platform": platform,
                        "remote_id": finish_id, "error_type": type(exc).__name__}
            message = str(exc)
            for name in ("META_PAGE_ACCESS_TOKEN", "YOUTUBE_CLIENT_SECRET",
                         "YOUTUBE_REFRESH_TOKEN"):
                secret = os.getenv(name, "")
                if secret:
                    message = message.replace(secret, "[REDACTED]")
            message = message[:500]
            connection.execute(
                """UPDATE deliveries SET status='uncertain',error=?
                   WHERE platform=? AND draft_id=?""",
                (message, platform, item["id"]),
            )
            connection.commit()
            return {"status": "needs_reconciliation", "published": False,
                    "platform": platform, "remote_id": finish_id, "error_type": type(exc).__name__,
                    "error": message, "retry_safe": False,
                    "note": "Check the platform manually; no automatic retry"}
    finally:
        connection.close()


__all__ = ["run", "SOURCE_PLATFORMS"]
