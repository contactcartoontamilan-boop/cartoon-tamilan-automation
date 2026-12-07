"""V12 licensed-source anime/cartoon news discovery and REVIEW-only briefs.

Use ONLY official RSS feeds you explicitly configure. Avoid third-party
anime poster reuploads; syndicated titles are leads, not verified facts.
"""
from __future__ import annotations

import calendar
import json
import re
import unicodedata
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
from ct_v14_news_photos import feed_photos
import requests
from bs4 import BeautifulSoup


def check_source(source):
    if not source.get("official_source_confirmed"):
        raise PermissionError("RSS source must be reviewed and confirmed official")
    url = source.get("url", "")
    host = urlsplit(url)
    if host.scheme != "https" or not host.hostname or host.username or host.password:
        raise ValueError("Official RSS feed must use HTTPS without credentials")
    if host.port and host.port != 443:
        raise ValueError("Only HTTPS port 443 supported")
    # Prevent SSRF through arbitrary IP/localhost URLs.
    import ipaddress
    try:
        ipaddress.ip_address(host.hostname)
        raise ValueError("RSS sources must use a real official hostname, not an IP")
    except ValueError as error:
        if "not an IP" in str(error):
            raise
    if host.hostname in {"localhost", "local", "metadata.google.internal"} or host.hostname.endswith(".local"):
        raise ValueError("Internal host cannot be used as RSS source")
    return url


def _dated_entry(entry):
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    if stamp:
        try:
            return datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _canonical_link(parts):
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
              if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit(("https", parts.hostname.lower().rstrip("."), parts.path or "/", urlencode(params), ""))


def _channel_owner(node, expected):
    """Atom may encode the channel resource without the UC prefix, or in author/uri."""
    declared = []
    if node.get("yt_channelid"):
        declared.append(str(node["yt_channelid"]))
    identity = str(node.get("id") or "")
    if identity.startswith("yt:channel:"):
        declared.append(identity.removeprefix("yt:channel:"))
    author_url = str((node.get("author_detail") or {}).get("href") or "")
    match = re.fullmatch(r"https?://(?:www\.)?youtube\.com/channel/(UC[\w-]{22})/?", author_url, re.ASCII)
    if match:
        declared.append(match[1])
    return bool(declared) and all(identity in (expected, expected[2:]) for identity in declared)


def discover_news(sources, session=None, max_per_source=5):
    if not 1 <= max_per_source <= 100:
        raise ValueError("max_per_source must be between 1 and 100")
    http = session or requests
    drafts = []
    for source in sources:
        url = check_source(source)
        response = http.get(url, timeout=15, allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("RSS source failed: HTTP " + str(response.status_code))
        raw = response.content
        if len(raw) > 1024 * 1024:
            raise ValueError("RSS feed too large")
        feed = feedparser.parse(raw)
        if not feed.version and not feed.entries:
            raise ValueError("Source did not return an RSS or Atom feed")
        channel = source.get("youtube_channel_id")
        if channel and (not re.fullmatch(r"UC[\w-]{22}", channel, flags=re.ASCII)
                        or url != "https://www.youtube.com/feeds/videos.xml?channel_id=" + channel
                        or not _channel_owner(feed.feed, channel)):
            raise ValueError("Studio feed owner differs from the configured channel")
        for entry in feed.entries[:max_per_source]:
            link = str(entry.get("link") or "").strip()
            parsed = urlsplit(link)
            configured_hosts = source.get("allowed_hosts", [])
            if not isinstance(configured_hosts, list):
                configured_hosts = []
            allowed_hosts = {str(value).lower().rstrip(".") for value in
                             ([urlsplit(url).hostname] + configured_hosts)}
            if (parsed.scheme != "https" or not parsed.hostname
                    or parsed.hostname.lower().rstrip(".") not in allowed_hosts
                    or parsed.username or parsed.password or parsed.port not in (None, 443)):
                continue
            link = _canonical_link(parsed)
            if channel:
                video_id = entry.get("yt_videoid") or str(entry.get("id") or "").removeprefix("yt:video:")
                watch = parsed.path == "/watch" and [v for k,v in parse_qsl(parsed.query) if k == "v"] == [video_id]
                if (not _channel_owner(entry, channel) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id)
                        or not (watch or parsed.path in ("/shorts/" + video_id, "/live/" + video_id))):
                    continue
                link = "https://www.youtube.com/watch?v=" + video_id
            title = unescape(str(entry.get("title") or ""))
            if re.search(r"</?[A-Za-z][^>]*>", title):
                title = BeautifulSoup(title, "html.parser").get_text(" ", strip=True)
            title = " ".join(unicodedata.normalize("NFC", "".join(
                c for c in title if c.isspace() or unicodedata.category(c) not in {"Cc", "Cf"})).split())[:220]
            if not title:
                continue
            published = _dated_entry(entry)
            eligible = (source.get("auto_publish") is True and published is not None
                        and (parsed.hostname not in {"www.youtube.com", "youtube.com"} or bool(channel))
                        and not re.search(r"\b(?:rumou?rs?|leaks?|leaked|unconfirmed|speculation)\b", title, re.I)
                        and (not source.get("announcements_only") or re.search(
                            r"\b(?:announc\w*|reveal\w*|premier\w*|launch\w*|releas\w*|trailers?|teasers?|"
                            r"dubs?|cast|debut\w*|unveil\w*|confirm\w*|dates?|stream\w*|previews?)\b"
                            r"|预告|預告|定档|定檔|首播|开播|開播|先导|先導|上映|公開|予告|特報", title, re.I)))
            drafts.append({
                "source": source.get("name", parsed.hostname),
                "source_feed": url, "headline": title, "source_link": link,
                "published_at_raw": str(entry.get("published") or ""),
                "published_at": published, "news_autopublish": bool(eligible),
                "category": source.get("category", "animation"),
                "studio_video": bool(channel),
                "photo_candidates": feed_photos(entry, link),
                "editorial_status": "source_verification_required",
                "image_rights_confirmed": False,
                "must_verify_facts": True,
                "note": "Review story accuracy and usage rights before writing news or publishing",
            })
    return drafts


def save_news(drafts, filename="output/v12/news_review_queue.json"):
    path = Path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temp:
        json.dump({"generated_at_utc": datetime.now(timezone.utc).isoformat(),
                   "status": "review_only", "entries": drafts}, temp, ensure_ascii=False, indent=2)
    Path(temp.name).replace(path)
    return path
