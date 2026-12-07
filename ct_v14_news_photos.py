"""Read the picture supplied for one verified news article or official studio upload."""
from html import unescape
from io import BytesIO
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup
from PIL import Image, ImageOps
import requests

from asset_pipeline import public_https


class SourcePhotoUnavailable(ValueError):
    """The exact update has no usable source photo yet."""


def _web(url):
    try:
        p = urlsplit(url)
        return bool(p.scheme == "https" and p.hostname and not p.username and not p.password
                    and p.port in (None, 443))
    except (ValueError, TypeError):
        return False


def _add(rows, raw, page, origin, credit=""):
    if not isinstance(raw, str) or not raw.strip():
        return
    try:
        url = urljoin(page, unescape(raw.strip()))
        parts = urlsplit(url)
    except ValueError:
        return
    if not _web(url) or parts.hostname in {"gravatar.com", "secure.gravatar.com"}:
        return
    if re.search(r"/(?:avatars|favicons)/|/(?:logo|favicon|placeholder|default[-_]og|social[-_]default)"
                 r"(?:[-_]\d+x\d+)?\.(?:png|gif|jpe?g|webp)$", parts.path, re.I):
        return
    credit = " ".join(str(credit or "").split())[:180]
    for row in rows:
        if row["url"] == url:
            if credit and not row["credit"]:
                row["credit"] = credit
            return
    if len(rows) < 12:
        rows.append({"url": url, "origin": origin, "credit": credit})


def _inline_photo(rows, node, page, origin):
    image = node if node.name == "img" else node.find("img")
    if not image:
        return
    figure = image.find_parent("figure")
    credit = figure.select_one(".credit, .image-credit, [itemprop=creditText]") if figure else None
    if figure and not credit:
        caption = figure.find("figcaption")
        if caption and re.search(r"©|copyright|courtesy|credit", caption.get_text(" ", strip=True), re.I):
            credit = caption
    for field in ("data-src", "data-original", "src"):
        _add(rows, image.get(field), page, origin, credit.get_text(" ", strip=True) if credit else "")


def feed_photos(entry, page):
    rows = []
    credits = entry.get("media_credit") or []
    credit = ", ".join(str(row.get("content") or row.get("value") or "") for row in credits
                       if isinstance(row, dict)).strip(", ")
    for media in entry.get("media_content", []):
        url = media.get("url", "")
        if (media.get("medium") == "image" or str(media.get("type", "")).startswith("image/")
                or re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", url, re.I)):
            _add(rows, url, page, "feed_photo", credit)
    for media in entry.get("links", []):
        if media.get("rel") == "enclosure" and str(media.get("type", "")).startswith("image/"):
            _add(rows, media.get("href"), page, "feed_photo", credit)
    for media in entry.get("media_thumbnail", []):
        _add(rows, media.get("url"), page, "feed_photo", credit)
    plain = entry.get("image")
    if isinstance(plain, dict):
        plain = plain.get("href") or plain.get("url")
    _add(rows, plain, page, "feed_photo", credit)
    for raw in [entry.get("summary", ""), *(row.get("value", "") for row in entry.get("content", []))]:
        if isinstance(raw, str) and "<img" in raw.lower():
            for node in BeautifulSoup(raw, "html.parser").find_all("img", limit=3):
                _inline_photo(rows, node, page, "feed_photo")
    return rows


def _article_photos(html, page):
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.select_one('link[rel="canonical"]')
    if canonical and canonical.get("href"):
        original, declared = urlsplit(page), urlsplit(urljoin(page, canonical["href"]))
        if (declared.hostname or "").removeprefix("www.") != (original.hostname or "").removeprefix("www.") or (
                declared.path.rstrip("/") != original.path.rstrip("/")):
            return []
    rows = []
    for selector in ('meta[property="og:image:secure_url"]', 'meta[property="og:image"]',
                     'meta[name="twitter:image"]', 'meta[property="twitter:image"]'):
        for node in soup.select(selector):
            _add(rows, node.get("content"), page, "article_photo")
    for node in soup.select("article figure img, .entry-content figure img, .post-thumbnail img, article picture img"):
        _inline_photo(rows, node, page, "article_photo")
    return rows


def _read(url, *, photo, http=requests):
    limit = 12*1024*1024 if photo else 3*1024*1024
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    headers = {"User-Agent": "CartoonTamilanNews/1.0", "Accept": "image/*" if photo else "text/html"}
    for _ in range(4):
        if not _web(url) or not public_https(url):
            raise ValueError("Invalid public source URL")
        if not photo and (urlsplit(url).hostname or "").removeprefix("www.") != host:
            raise ValueError("Article redirected outside its publisher")
        with http.get(url, headers=headers, stream=True, allow_redirects=False, timeout=(4, 10)) as response:
            if response.status_code in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                url = urljoin(url, response.headers["Location"])
                continue
            response.raise_for_status()
            mime = response.headers.get("Content-Type", "").lower().split(";")[0].strip()
            if response.status_code != 200 or (not mime.startswith("image/") if photo else
                                               mime not in ("text/html", "application/xhtml+xml")):
                raise ValueError("Unexpected source response")
            if int(response.headers.get("Content-Length") or 0) > limit:
                raise ValueError("Source response too large")
            data = bytearray()
            for part in response.iter_content(65536):
                if len(data) + len(part) > limit:
                    raise ValueError("Source response too large")
                data.extend(part)
            return bytes(data), url
    raise ValueError("Too many source redirects")


def _studio_photos(link, supplied):
    page = urlsplit(link)
    ids = parse_qs(page.query).get("v", [])
    if (page.hostname != "www.youtube.com" or page.path != "/watch" or len(ids) != 1
            or not re.fullmatch(r"[A-Za-z0-9_-]{11}", ids[0])):
        return []
    vid = ids[0]
    rows = []
    _add(rows, f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg", link, "studio_thumbnail")
    for spec in supplied:
        p = urlsplit(spec["url"])
        if re.fullmatch(r"i\d*\.ytimg\.com", p.hostname or "") and p.path.startswith((f"/vi/{vid}/", f"/vi_webp/{vid}/")):
            _add(rows, spec["url"], link, "studio_thumbnail", spec.get("credit"))
    _add(rows, f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", link, "studio_thumbnail")
    return rows


def _first_usable(rows, tried):
    for spec in rows:
        url = spec["url"]
        if url in tried:
            continue
        tried.add(url)
        try:
            raw, final = _read(url, photo=True)
            with Image.open(BytesIO(raw)) as source:
                if (source.format not in {"JPEG", "PNG", "WEBP", "AVIF"} or source.width*source.height > 30_000_000
                        or min(source.size) < 180 or max(source.size) < 320):
                    continue
                source.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
                photo = ImageOps.exif_transpose(source).convert("RGB")
            return photo, dict(spec, url=final)
        except (OSError, ValueError, requests.RequestException, Image.DecompressionBombError):
            continue
    return None


def source_photo(item, candidates):
    link = item["source_link"]
    tried = set()
    if item["studio_video"]:
        match = _first_usable(_studio_photos(link, candidates), tried)
    else:
        match = _first_usable(candidates, tried)
        if not match:
            try:
                html, final = _read(link, photo=False)
                if urlsplit(link).path.rstrip("/") == urlsplit(final).path.rstrip("/"):
                    match = _first_usable(_article_photos(html, final), tried)
            except (OSError, ValueError, requests.RequestException):
                pass
    if not match:
        raise SourcePhotoUnavailable("No usable photo from this official update")
    return match
