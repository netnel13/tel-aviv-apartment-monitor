"""Make a single-file HTML report with small, cached embedded photos."""
from __future__ import annotations

import base64
import hashlib
import html
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.request import Request, urlopen

from .store import image_from_browser


IMAGE_TAG = re.compile(r'(<img class="post-image" src=")([^"]+)(")')
MAX_DOWNLOAD_BYTES = 3_000_000
MAX_REPORT_BYTES = 42_000_000  # Telegram's document upload limit is larger than this.
MIME_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def portable_document(document: str, *, include_originals: bool = True,
                      health_document: str | None = None) -> str:
    """Static attachment: every section is readable with JavaScript disabled."""
    document = re.sub(r'<script\b[^>]*>.*?</script\s*>', '', document, flags=re.I | re.S)
    if not include_originals:
        # Remove the content before embedding, so excluded photos are not downloaded.
        document = re.sub(r"<section\b(?=[^>]*\bid=[\"']originals[\"'])[^>]*>.*?</section\s*>",
                          '', document, flags=re.I | re.S)
        document = re.sub(r"<a\b(?=[^>]*(?:data-tab=[\"']originals[\"']|href=[\"']#originals[\"']))[^>]*>.*?</a\s*>",
                          '', document, flags=re.I | re.S)
        document = re.sub(r"<button\b(?=[^>]*data-tab=[\"']originals[\"'])[^>]*>.*?</button\s*>",
                          '', document, flags=re.I | re.S)
        document = re.sub(r'<p class="interest-help">.*?</p>', '', document, flags=re.S)
    # A downloaded attachment has no sibling health.html. Keep navigation in-file.
    health = re.search(r'<section id="health">(.*?)</section>', health_document or '', re.S)
    if health:
        styles = re.findall(r'(?:\.health[^{}]*|#health[^{}]*)\{[^{}]*\}', health_document)
        embedded = ('<style>' + '\n'.join(styles) + '</style><section id="health" dir="rtl">'
                    '<h2>מצב המערכת והקבוצות</h2><p><a href="#matches">חזרה למודעות ↑</a></p>'
                    + health[1] + '</section>')
        if '<footer>' in document:
            document = document.replace('<footer>', embedded + '<footer>', 1)
        else:
            document = document.replace('</main>', embedded + '</main>', 1)
        document = re.sub(r'''href=["']health\.html["']''', 'href="#health"', document)
    else:
        document = re.sub(r'''<a\b[^>]*href=["']health\.html["'][^>]*>.*?</a>''', '', document, flags=re.S)
    document = re.sub(r'''href=["']report(?:-telegram)?\.html["']''', 'href="#matches"', document)
    # Interactive reports keep the large originals tab inert until it is opened.
    # Static attachments need every card in normal document flow.
    document = re.sub(r'<template id="original-listings">(.*?)</template>', r'\1', document, flags=re.S)
    document = re.sub(r'<div class="original-view-controls">.*?</div>', '', document, flags=re.S)
    document = re.sub(r'<noscript>.*?</noscript>', '', document, flags=re.S)
    document = re.sub(r'<meta\b[^>]*http-equiv=["\x27]refresh["\x27][^>]*>', '', document, flags=re.I)
    # Also support sending an older saved report without another scan/review.
    document = re.sub(
        r'<button\b[^>]*data-tab="(matches|stretch|possible|originals)"[^>]*>(.*?)</button>',
        lambda m: f'<a href="#{m[1]}" data-tab="{m[1]}">{m[2]}</a>', document, flags=re.S)
    document = re.sub(r'<section\b([^>]*\bclass="[^"]*\bpanel\b[^"]*"[^>]*)>',
                      lambda m: '<section' + re.sub(r'\s+hidden(?:="[^"]*")?', '', m[1]) + '>', document)
    document = re.sub(r'<div class="photo-controls">.*?</div>', '', document, flags=re.S)
    note = ('Offline Telegram report. All sections are visible; use the section links or scroll down. '
            'Swipe or scroll sideways through photos. Embedded photos do not require Facebook access.')
    if 'lang="he"' in document:
        note = 'דוח לא מקוון. כל המדורים גלויים; אפשר לנווט ביניהם או לגלול. החליקו לצדדים בין התמונות. התמונות המוטמעות אינן דורשות גישה לפייסבוק.'
    document = re.sub(r'(<span id="delivery-note">).*?(</span>)',
                      lambda m: m[1] + note + m[2], document, flags=re.S)
    return document


def _download_thumbnail(url: str) -> tuple[str, bytes]:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=10) as response:
        mime = response.headers.get_content_type()
        if mime not in MIME_TYPES:
            raise ValueError("Facebook returned a non-image response")
        raw = response.read(MAX_DOWNLOAD_BYTES + 1)
    if len(raw) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Facebook image is too large")
    with tempfile.TemporaryDirectory(prefix="apartment-photo-") as directory:
        original = Path(directory) / "original"
        thumbnail = Path(directory) / "thumbnail.jpg"
        original.write_bytes(raw)
        converted = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "62",
             "-Z", "540", str(original), "--out", str(thumbnail)],
            capture_output=True, timeout=15, check=False)
        if converted.returncode == 0 and thumbnail.is_file():
            smaller = thumbnail.read_bytes()
            if len(smaller) < len(raw):
                return "image/jpeg", smaller
    return mime, raw


def _cached_image(url: str, cache_dir: Path, fetcher) -> tuple[str, bytes]:
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    metadata = cache_dir / f"{key}.json"
    content = cache_dir / f"{key}.bin"
    if metadata.is_file() and content.is_file():
        try:
            mime = json.loads(metadata.read_text(encoding="utf-8"))["mime"]
            data = content.read_bytes()
            if mime in MIME_TYPES and len(data) <= MAX_DOWNLOAD_BYTES:
                return mime, data
        except (OSError, KeyError, ValueError):
            pass
    mime, data = fetcher(url)
    if mime not in MIME_TYPES or not data or len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("Invalid downloaded image")
    cache_dir.mkdir(parents=True, exist_ok=True)
    content.write_bytes(data)
    metadata.write_text(json.dumps({"mime": mime}), encoding="utf-8")
    return mime, data


def embed_report_images(source: Path, target: Path, *, cache_dir: Path,
                        fetcher=_download_thumbnail,
                        max_report_bytes: int = MAX_REPORT_BYTES,
                        include_originals: bool = True,
                        health_source: Path | None = None) -> tuple[Path, int, int]:
    """Embed report images in order, prioritizing matches before original posts."""
    health_document = health_source.read_text(encoding="utf-8") if health_source and health_source.is_file() else None
    document = portable_document(source.read_text(encoding="utf-8"), include_originals=include_originals,
                                 health_document=health_document)
    size = len(document.encode("utf-8"))
    embedded = 0
    unavailable = 0
    resolved: dict[str, str | None] = {}

    def replace(match: re.Match) -> str:
        nonlocal size, embedded, unavailable
        url = html.unescape(match.group(2))
        from .yad2_import import image_url as yad2_image
        if not (image_from_browser(url) or yad2_image(url)):
            unavailable += 1
            return match.group(0)
        if url not in resolved:
            try:
                mime, data = _cached_image(url, cache_dir, fetcher)
                resolved[url] = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
            except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired):
                resolved[url] = None
        data_uri = resolved[url]
        if data_uri is None:
            unavailable += 1
            return match.group(0)
        extra = len(data_uri) - len(match.group(2))
        if size + extra > max_report_bytes:
            unavailable += 1
            return match.group(0)
        size += extra
        embedded += 1
        return match.group(1) + data_uri + match.group(3)

    result = IMAGE_TAG.sub(replace, document)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".html.tmp")
    temporary.write_text(result, encoding="utf-8")
    temporary.replace(target)
    return target, embedded, unavailable
