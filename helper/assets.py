"""Cache-friendly delivery of Helper's own public static assets.

Only files whose bytes are shipped in the image are covered here: they hold no
secrets and are identical for every visitor. Pages, APIs and guide images keep
the application-wide ``no-store``.
"""
from functools import cache
import gzip
import hashlib
import os
from pathlib import Path
import re
import time
from typing import get_args
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import Response
from starlette.staticfiles import StaticFiles

from .schemas import Accent

DEFAULT_ACCENT: Accent = "teal"
STATIC = Path(__file__).parent / "static"
TEXT_SUFFIXES = {".js", ".css", ".svg", ".json", ".html", ".txt"}
MEDIA_TYPES = {".js": "application/javascript", ".css": "text/css", ".svg": "image/svg+xml",
               ".json": "application/json", ".html": "text/html", ".txt": "text/plain"}
REFERENCE = re.compile(r'((?:src|href)=")(/_helper/(?:static/[^"?#]+\.(?:js|css)|native\.(?:js|css)))(")')
MIN_COMPRESS = 1024
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"


_VERSION = {"signature": None, "value": "", "checked": -1e9}


def version() -> str:
    """One short hash over every shipped static file: any change busts every cached URL.

    Re-hashed only when a file's size or mtime moves, so a checkout edited under a running
    server never keeps an old version string on new bytes.
    """
    if time.monotonic() - _VERSION["checked"] < 1:
        return _VERSION["value"]
    _VERSION["checked"] = time.monotonic()
    files = sorted(path for path in STATIC.rglob("*") if path.is_file())
    signature = tuple((path.as_posix(), path.stat().st_mtime_ns, path.stat().st_size) for path in files)
    if signature != _VERSION["signature"]:
        digest = hashlib.sha256()
        for path in files:
            digest.update(path.relative_to(STATIC).as_posix().encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        _VERSION.update(signature=signature, value=digest.hexdigest()[:12])
    return _VERSION["value"]


def versioned(url: str) -> str:
    return f"{url}?v={version()}"


def safe_accent(value) -> Accent:
    return value if value in get_args(Accent) else DEFAULT_ACCENT


def rewrite(html: str, accent: Accent = DEFAULT_ACCENT) -> str:
    """Personalize only the uncached HTML shell; asset URLs depend on shipped bytes alone."""
    html = html.replace('<html', f'<html data-accent="{safe_accent(accent)}"', 1)
    tag = version()
    return REFERENCE.sub(lambda match: match.group(1) + match.group(2) + "?v=" + tag + match.group(3), html)


def wants_gzip(request_headers) -> bool:
    for part in request_headers.get("accept-encoding", "").lower().split(","):
        coding, _, params = part.partition(";")
        if coding.strip() in {"gzip", "x-gzip"}:
            quality = params.strip()
            return not (quality.startswith("q=") and quality[2:].strip() in {"0", "0.0", "0.00", "0.000"})
    return False


@cache
def _gzipped(key, data: bytes) -> bytes:
    return gzip.compress(data, compresslevel=9, mtime=0)


def _matches(header: str | None, tag: str) -> bool:
    if not header:
        return False
    return header.strip() == "*" or any(item.strip().removeprefix("W/") == tag for item in header.split(","))


def asset_response(request_headers, data: bytes, media_type: str, *, current: bool, method: str = "GET") -> Response:
    """Serve ``data`` with validators, optional gzip and the right cache policy.

    ``current`` means the URL carries this build's ``?v=`` value.
    """
    gzip_ok = wants_gzip(request_headers) and len(data) >= MIN_COMPRESS
    digest = hashlib.sha256(data).hexdigest()[:32]
    tag = f'"{digest}-gz"' if gzip_ok else f'"{digest}"'
    headers = {"Cache-Control": IMMUTABLE if current else REVALIDATE, "ETag": tag, "Vary": "Accept-Encoding"}
    if _matches(request_headers.get("if-none-match"), tag):
        return Response(status_code=304, headers=headers)
    body = _gzipped(digest, data) if gzip_ok else data
    if gzip_ok:
        headers["Content-Encoding"] = "gzip"
    if method == "HEAD":
        headers["Content-Length"] = str(len(body))
        return Response(status_code=200, headers=headers, media_type=media_type)
    return Response(body, headers=headers, media_type=media_type)


def is_current(request: Request) -> bool:
    return parse_qs(request.url.query).get("v") == [version()]


class AssetFiles(StaticFiles):
    """StaticFiles with content validators, gzip for text files and a long cache for versioned URLs."""

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        suffix = Path(full_path).suffix.lower()
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        current = query.get("v") == [version()]
        if suffix in TEXT_SUFFIXES and status_code == 200 and scope["method"] in {"GET", "HEAD"}:
            headers = {key.decode("latin-1"): value.decode("latin-1") for key, value in scope.get("headers", [])}
            return asset_response(headers, Path(os.fspath(full_path)).read_bytes(), MEDIA_TYPES[suffix],
                                  current=current, method=scope["method"])
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = IMMUTABLE if current else REVALIDATE
        return response


CACHEABLE_PATHS = {"/_helper/native.js", "/_helper/native.css"}
COMPRESSIBLE_PORTAL = {"/_helper/api/portal/catalog", "/_helper/api/portal/gallery/feed", "/_helper/api/portal/gallery/previews"}


# Guide pictures never change under their random id, and the guide text revalidates by ETag.
GUIDE_CACHE_PATH = re.compile(r"/_helper/api/(?:(?:portal|public)/guide|(?:portal|public|admin)/guide/images/[0-9a-f]{32})")


def keeps_cache_policy(path: str, status: int) -> bool:
    """Whether the response may carry the asset cache policy instead of ``no-store``."""
    return status in {200, 304} and (path.startswith("/_helper/static/") or path.startswith("/static/") or path in CACHEABLE_PATHS
                                     or GUIDE_CACHE_PATH.fullmatch(path) is not None)


# Scripts and styles each portal feature page needs besides its core. A file that no
# list names is not sent; ``feature.html`` stays the complete reference list.
# gallery-view.css also styles the group badge that every page header may show.
FEATURE_CORE = {"style.css", "feature-view.css", "gallery-view.css", "feature.js"}
FEATURE_ASSETS = {
    "benchmark": {"gallery-view.js"},
    "pricing": {"price-detail.js", "price-detail.css", "group-costs.js", "group-costs.css"},
    "polls": {"polls.js", "polls.css"},
    "ranking": {"price-detail.js", "price-detail.css"},
    "catalog": {"price-detail.js", "price-detail.css"},
    "operations": {"icons.js", "payment-icons.js", "subscription-platform.js", "operations-view.js", "operations-view.css"},
    "guide": {"guide-steps.js", "guide-steps.css", "onboarding.js", "onboarding.css"},
}
_STATIC_LINE = re.compile(r"/_helper/static/([^\"?#]+)")


def feature_page(html: str, module: str, accent: Accent = DEFAULT_ACCENT) -> str:
    """The feature shell with only the module's assets, referenced by versioned URLs."""
    allowed = FEATURE_CORE | FEATURE_ASSETS.get(module, set())
    kept = []
    for line in html.splitlines(keepends=True):
        match = _STATIC_LINE.search(line)
        if match and match.group(1) not in allowed and ("<script" in line or "<link" in line):
            continue
        kept.append(line)
    return rewrite("".join(kept), accent)
