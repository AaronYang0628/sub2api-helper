"""Images and picture-text steps for the guides, shared by the per-group key guides and the
site's first-use handbook.

An uploaded image is decoded completely, re-encoded and stripped of metadata before it is
stored: what the guide later serves is what Pillow wrote, never the bytes that arrived. A
document names its images by an opaque 32-hex id inside one scope (one group of one bound
site, or the site's handbook); nothing crosses a scope, and a save only commits references
that resolve inside it. Saving one document is a single transaction: the stored document,
the references it commits, the removal of images it no longer uses and the expiry of
uploads that were never saved either all happen or none of them does.
"""

import asyncio
import base64
import io
import json
import re
import secrets
import time
from typing import Literal
from unicodedata import category

from fastapi import HTTPException
from PIL import Image, ImageOps
from pydantic import ConfigDict, Field, field_validator, model_validator

from .schemas import Input

# Built-in illustrations are local files served from /_helper/static/guides/<slug>.webp;
# a document only ever names one of these slugs, never a path or a URL.
BUILTIN_SLUGS = frozenset(
    ("keys", "topup", "redeem", "status", "models", "errors", "error-detail", "claude", "codex", "gemini", "opencode"))
UPLOADED_ID = re.compile(r"[0-9a-f]{32}")
BUILTIN_REF = re.compile(r"builtin:([a-z-]+)")

MAX_BYTES = 2 * 1024 * 1024  # one upload, before and after re-encoding
MAX_PIXELS = 16_000_000
MAX_DIMENSION = 8192
# Per scope: uploads count against the quota until a save commits them or they expire.
MAX_COUNT = 64
MAX_TOTAL_BYTES = 16 * 1024 * 1024
PENDING_TTL_SECONDS = 24 * 60 * 60  # an upload nobody saved is reclaimed after a day

FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS guide_images (
        scope TEXT NOT NULL, id TEXT NOT NULL,
        format TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
        data BLOB NOT NULL, state TEXT NOT NULL,
        created REAL NOT NULL,
        PRIMARY KEY (scope, id))""",
)

SETTINGS_UPSERT = "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"


def is_uploaded_id(value):
    return isinstance(value, str) and UPLOADED_ID.fullmatch(value) is not None


def _walk(node):
    """Every dict inside a JSON-shaped value, the node itself first."""
    if isinstance(node, dict):
        yield node
        for item in node.values():
            yield from _walk(item)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def image_references(value):
    """The uploaded-image ids a stored document's steps name, wherever the document nests them.
    Only a step object can carry a reference: hex text inside a code block is not one."""
    found = set()
    for node in _walk(value):
        if node.get("kind") == "step":
            image = node.get("image")
            if is_uploaded_id(image):
                found.add(image)
    return found


def document_has_steps(value):
    """Whether anything inside the value is a picture-text step. Checked on the raw stored
    document, valid or not: an editor that cannot show steps must never overwrite one."""
    return any(node.get("kind") == "step" for node in _walk(value))


def _plain(value, limit, name):
    if len(value) > limit:
        raise ValueError(f"{name}不能超过 {limit} 个字符")
    if any(char not in "\n\t" and category(char) in {"Cc", "Cs"} for char in value):
        raise ValueError(f"{name}只能包含可见字符、换行和制表符")
    return value


def _multiline(value):
    # Browsers submit LF. Accept a Windows line ending, never a bare CR.
    return value.replace("\r\n", "\n") if isinstance(value, str) else value


class GuideStep(Input):
    """One picture-text step: what to do, an annotated illustration, how to confirm it worked.
    Title, text and caption are shown as typed; nothing in a step is run or fetched. The image
    is a built-in slug or the opaque id of an upload within the document's own scope."""
    # Text keeps its indentation and its final newline. Keep Input's extra='forbid'.
    model_config = ConfigDict(str_strip_whitespace=False)
    kind: Literal["step"]
    title: str = Field(strict=True)
    text: str = ""
    image: str = ""
    caption: str = ""

    @field_validator("title")
    @classmethod
    def bounded_title(cls, value):
        value = value.strip() if isinstance(value, str) else value
        if (not isinstance(value, str) or len(value) > 60 or not value.strip()
                or any(category(char) in {"Cc", "Cs", "Cf"} for char in value)):
            raise ValueError("步骤标题须为 1 至 60 个可见字符")
        return value

    @field_validator("text", "caption", mode="before")
    @classmethod
    def normalize(cls, value):
        return _multiline(value)

    @field_validator("text")
    @classmethod
    def bounded_text(cls, value):
        return _plain(value, 2000, "步骤说明")

    @field_validator("caption")
    @classmethod
    def bounded_caption(cls, value):
        return _plain(value, 200, "图片说明")

    @field_validator("image")
    @classmethod
    def valid_image(cls, value):
        if not isinstance(value, str):
            raise ValueError("图片引用无效")
        if not value:
            return ""
        builtin = BUILTIN_REF.fullmatch(value)
        if builtin is not None and builtin.group(1) in BUILTIN_SLUGS:
            return value
        if is_uploaded_id(value):
            return value
        raise ValueError("图片须为内置插图或已上传图片的引用")

    @model_validator(mode="after")
    def content_present(self):
        if not self.text.strip() and not self.image:
            raise ValueError("步骤需要说明文字或图片")
        return self


def _convert(img, fmt):
    """Re-express the decoded image in a mode its format encodes losslessly and every
    browser renders the same way: no palettes, no CMYK, no 16-bit channels."""
    alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    if fmt == "JPEG":
        return img if img.mode in ("RGB", "L") else img.convert("RGB")
    if alpha:
        return img if img.mode == "RGBA" else img.convert("RGBA")
    return img if img.mode == "RGB" else img.convert("RGB")


def _encode(body):
    """Decode one bounded still image. Never copy the original encoder metadata."""
    try:
        with Image.open(io.BytesIO(body), formats=tuple(FORMATS)) as img:
            fmt = img.format
            if getattr(img, 'is_animated', False) or getattr(img, 'n_frames', 1) > 1:
                raise HTTPException(422, '仅支持静态图片，不支持动图')
            width, height = img.size
            if width > MAX_DIMENSION or height > MAX_DIMENSION or width * height > MAX_PIXELS:
                raise HTTPException(422, '图片像素超出限制，请缩小后再上传')
            ImageOps.exif_transpose(img, in_place=True)
            img.load()
            pixels = _convert(img, fmt)
            # Pillow otherwise inherits PNG ICC profiles and JPEG comments on save.
            pixels.info.clear()
            out = io.BytesIO()
            options = {'PNG': {'optimize': True}, 'JPEG': {'quality': 90, 'optimize': True}, 'WEBP': {'quality': 95}}
            pixels.save(out, format=fmt, **options[fmt])
            return fmt, *pixels.size, out.getvalue()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, '图片无效或损坏，仅支持静态 PNG、JPEG 或 WebP') from None


class GuideImages:
    """Uploaded illustrations of one scope, in the store's own database and under its lock.
    The bytes served later are always the re-encoded ones; the original upload, its metadata
    and any remote reference never survive decoding."""

    def __init__(self, store):
        self._store = store
        self._encoder = asyncio.Semaphore(1)  # bound concurrent full-resolution decodes in the single worker
        with store._lock, store._db:
            store._db.executescript(";".join(SCHEMA))

    async def upload(self, request, scope):
        """Decode, limit, re-encode and store one upload; the answer is only its opaque id."""
        body = await request.body()
        if len(body) > MAX_BYTES:
            raise HTTPException(413, "图片不能超过 2 MiB")
        if not body:
            raise HTTPException(422, "图片内容为空")
        async with self._encoder:
            fmt, width, height, data = await asyncio.to_thread(_encode, body)
        if len(data) > MAX_BYTES:
            raise HTTPException(422, "图片重新编码后仍超过 2 MiB，请缩小后再上传")
        now = time.time()
        with self._store._lock, self._store._db as db:
            # An abandoned draft must not permanently fill the quota and block the next upload.
            db.execute("DELETE FROM guide_images WHERE scope=? AND state='pending' AND created < ?",
                       (scope, now - PENDING_TTL_SECONDS))
            count, total = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(LENGTH(data)),0) FROM guide_images WHERE scope=?", (scope,)).fetchone()
            if count >= MAX_COUNT or total + len(data) > MAX_TOTAL_BYTES:
                raise HTTPException(422, "图片空间已满，请删除不再使用的图片后重试")
            image_id = secrets.token_hex(16)
            while db.execute("SELECT 1 FROM guide_images WHERE scope=? AND id=?", (scope, image_id)).fetchone():
                image_id = secrets.token_hex(16)
            db.execute(
                "INSERT INTO guide_images(scope,id,format,width,height,data,state,created) VALUES (?,?,?,?,?,?,?,?)",
                (scope, image_id, fmt, width, height, data, "pending", now))
        return {"id": image_id}

    def read(self, scope, image_id):
        """The image as a data URL for the guide pages, or 404: no headers of the original
        upload survive, and an id is only ever meaningful inside its own scope."""
        if not is_uploaded_id(image_id):
            raise HTTPException(404, "图片不存在")
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT format, data FROM guide_images WHERE scope=? AND id=?", (scope, image_id)).fetchone()
        if row is None or row["format"] not in FORMATS:
            raise HTTPException(404, "图片不存在")
        encoded = base64.b64encode(row["data"]).decode("ascii")
        return {"src": f"data:{FORMATS[row['format']]};base64,{encoded}"}

    def stat(self, scope, image_id):
        """Dimensions and size for the audit line of an upload; never the image itself."""
        with self._store._lock:
            row = self._store._db.execute(
                "SELECT width, height, LENGTH(data) AS bytes FROM guide_images WHERE scope=? AND id=?",
                (scope, image_id)).fetchone()
        return None if row is None else dict(row)

    def save(self, scope, value):
        """Store the document and reconcile its images in one transaction: references must
        resolve inside the scope and become committed, images the document stopped using are
        removed, and uploads nobody ever saved are reclaimed once they expire. A missing
        reference refuses the whole save, leaving the previous document and images intact."""
        refs = image_references(value)
        cutoff = time.time() - PENDING_TTL_SECONDS
        with self._store._lock, self._store._db as db:
            if refs:
                marks = ",".join("?" for _ in refs)
                found = {row["id"] for row in db.execute(
                    f"SELECT id FROM guide_images WHERE scope=? AND id IN ({marks})", (scope, *sorted(refs)))}
                if found != refs:
                    raise HTTPException(409, "图片已失效，请重新上传后再保存")
                db.execute(
                    f"UPDATE guide_images SET state='committed' WHERE scope=? AND state='pending' AND id IN ({marks})",
                    (scope, *sorted(refs)))
                db.execute(
                    f"DELETE FROM guide_images WHERE scope=? AND state='committed' AND id NOT IN ({marks})",
                    (scope, *sorted(refs)))
            else:
                db.execute("DELETE FROM guide_images WHERE scope=? AND state='committed'", (scope,))
            db.execute(
                "DELETE FROM guide_images WHERE scope=? AND state='pending' AND created < ?", (scope, cutoff))
            if value is None:
                db.execute("DELETE FROM settings WHERE key=?", (scope,))
            else:
                db.execute(SETTINGS_UPSERT, (scope, json.dumps(value)))
