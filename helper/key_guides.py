"""Helper-only guides for the native lists: plain text an administrator keeps per group
and the holders of a key in that group read next to their key.

Nothing is written upstream. The text lives in the helper's own store under the bound
sub2api instance, because group IDs belong to one site, and it is served only after the
caller was verified against that site on the request itself.
"""

import hashlib
from typing import Annotated
from unicodedata import category

from fastapi import Depends, HTTPException, Path, Request
from pydantic import ConfigDict, Field, field_validator

from .schemas import Input
from .upstream import UpstreamError

MAX_LENGTH = 2000
# A guide is typed into a textarea: line breaks and tabs, otherwise visible characters.
LINE_BREAKS = "\n\t"


def is_guide(text):
    """Whether a value is a guide as this version serves it: bounded text without control
    characters or unpaired surrogates. Applied to stored text as well as to input, so a
    document that is no longer valid is never served."""
    return (isinstance(text, str) and len(text) <= MAX_LENGTH
            and all(char in LINE_BREAKS or category(char) not in {"Cc", "Cs"} for char in text))


class KeyGuide(Input):
    # Code snippets may start with indentation or end in a newline. Keep Input's extra='forbid'.
    model_config = ConfigDict(str_strip_whitespace=False)
    text: str = Field(strict=True)

    @field_validator("text", mode="before")
    @classmethod
    def normalize(cls, value):
        if isinstance(value, str):
            # Browsers submit LF. Accept a Windows line ending, never a bare CR.
            return value.replace("\r\n", "\n")
        return value

    @field_validator("text")
    @classmethod
    def bounded_plain_text(cls, value):
        if len(value) > MAX_LENGTH:
            raise ValueError(f"接入指南不能超过 {MAX_LENGTH} 个字符")
        if not is_guide(value):
            raise ValueError("接入指南只能包含可见字符、换行和制表符")
        return value if value.strip() else ""


class KeyGuides:
    """One bound site's guides. Group IDs belong to a sub2api instance, so the store key
    names that instance: a helper re-bound to another site never serves the previous
    site's text under the same group ID."""

    def __init__(self, store, site):
        self._store, self._site = store, site

    def _key(self, group_id):
        site = (self._site() or "").strip().rstrip("/")
        if not site:
            raise HTTPException(503, "请先连接 sub2api，再读取或保存接入指南")
        return "key_guide:" + hashlib.sha256(site.encode()).hexdigest() + f":{group_id}"

    def read(self, group_id):
        """The stored guide, or None when there is none or it is no longer valid text."""
        text = self._store.get_setting(self._key(group_id))
        return text if is_guide(text) else None

    def write(self, group_id, text):
        key = self._key(group_id)
        if text:
            self._store.set_setting(key, text)
        else:  # Clearing removes the row: an absent guide is an empty one.
            self._store.delete_setting(key)


def install_key_guide_api(app, store, upstream, site, native_admin, native_user, limit):
    """Two native entry points behind the application's own identity checks: an
    administrator keeps a guide per group; a member reads the guide of the group their
    own key is bound to right now. The member never names a group."""
    guides = KeyGuides(store, site)
    prefix = "/_helper/api/native"
    positive_id = Annotated[int, Path(gt=0)]

    async def require_group(group_id):
        try:
            row = await upstream.get_group(group_id)
        except UpstreamError as exc:
            if exc.status == 404:
                raise HTTPException(404, "分组不存在或管理员 Key 无权访问") from None
            if exc.status == 403:
                raise HTTPException(403, "管理员 Key 无权读取分组") from None
            raise HTTPException(502, "无法确认分组状态，请稍后重试") from None
        # get_group compares loosely (True equals 1): the ID has to be the real integer.
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != group_id:
            raise HTTPException(502, "上游分组响应不完整，已停止操作")

    @app.get(prefix + "/groups/{group_id}/key-guide")
    async def get_group_guide(group_id: positive_id, actor=Depends(native_admin)):
        await require_group(group_id)
        return {"text": guides.read(group_id) or ""}

    @app.put(prefix + "/groups/{group_id}/key-guide")
    async def put_group_guide(value: KeyGuide, request: Request, group_id: positive_id, actor=Depends(native_admin)):
        limit(request, "native.key_guide", 30)
        await require_group(group_id)
        guides.write(group_id, value.text)
        # The guide is text for members, not an audit record: keep its size, not its content.
        size = f"length={len(value.text)}" if value.text else "cleared"
        store.audit("native.key_guide", group_id, detail=f"actor={actor['id']} {size}")
        return {"text": value.text}

    @app.get(prefix + "/keys/{key_id}/key-guide")
    async def get_key_guide(key_id: positive_id, identity=Depends(native_user)):
        try:
            group_id = await upstream.user_key_group(identity["token"], key_id, identity["profile"]["id"])
        except UpstreamError as exc:
            if exc.status == 404:
                raise HTTPException(404, "密钥不存在或无权查看") from None
            if exc.status in (401, 403):
                raise HTTPException(401, "sub2api 登录已失效") from None
            raise HTTPException(502, "无法读取密钥信息，请稍后重试") from None
        # An unbound key has no group, and therefore no guide.
        text = guides.read(group_id) if group_id is not None else None
        return {"text": text or ""}
