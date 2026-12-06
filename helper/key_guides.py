"""Helper-only guides for the native lists: the notes an administrator keeps per group and,
with them, the clients (agent harnesses and CLIs), their systems and copyable blocks that show
the holders of a key in that group how to use it. Nothing in a guide is run or fetched.

Nothing is written upstream. A guide lives in the helper's own store under the bound
sub2api instance, because group IDs belong to one site, and it is served only after the
caller was verified against that site on the request itself. One row keeps either the notes
alone (a string, all the first version had) or the document {text, mode, base_url, model,
clients}. The notes are the document's text, so a reader from before clients existed still
shows them.
"""

import hashlib
import ipaddress
import json
import re
from typing import Annotated, Literal
from unicodedata import category

from fastapi import Depends, HTTPException, Path, Request
from pydantic import ConfigDict, Field, field_validator, model_validator
from pydantic import ValidationError

from .schemas import Input
from .upstream import UpstreamError

MAX_LENGTH = 2000
# A guide is typed into a textarea: line breaks and tabs, otherwise visible characters.
LINE_BREAKS = "\n\t"
# A document: clients, each with systems, each with blocks. Names are single-line labels.
MAX_CLIENTS = 16
MAX_SYSTEMS = 8
MAX_BLOCKS = 8
NAME_LENGTH = 40
TITLE_LENGTH = 60
BLOCK_LENGTH = 2000
BASE_URL_LENGTH = 200
MODEL_LENGTH = 150
# The whole document as compact JSON in UTF-8, the way the editor sends and receives it, stays
# at most this large: half of what the body middleware lets a Helper write carry.
MAX_DOCUMENT_BYTES = 32768

FIELDS = frozenset(("text", "mode", "base_url", "model", "clients"))
# One fixed shape: http or https, a host or a bracketed IPv6 address, a port, a path of plain
# segments, and at most one slash at the end. Nothing else can appear in it.
BASE_URL = re.compile(
    r"https?://(?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"
    r"(?::(?P<port>[0-9]{1,5}))?(?P<path>(?:/[A-Za-z0-9._~-]+)*)/?")
# Letters and digits first: a model ID lands inside quoted values and must not read as an option.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")


def is_plain(text):
    """Text without control characters or unpaired surrogates, so it is shown as typed and can
    always be stored and sent."""
    return all(char in LINE_BREAKS or category(char) not in {"Cc", "Cs"} for char in text)


def is_guide(text):
    """Whether a value is the notes as this version serves them: plain text within the limit.
    Applied to stored text as well as to input, so text that is no longer valid is never
    served."""
    return isinstance(text, str) and len(text) <= MAX_LENGTH and is_plain(text)


def is_base_url(value):
    """Whether a value is an address of the one shape that may be substituted: http or https, a
    host or a whole bracketed IPv6 address, a port, a path of plain steps, and at most one slash
    at the end. It carries no blank, quote, backslash, dollar, percent or ampersand, and no user,
    query or fragment."""
    if not isinstance(value, str) or len(value) > BASE_URL_LENGTH:
        return False
    match = BASE_URL.fullmatch(value)
    if match is None:
        return False
    steps = match["path"].split("/")[1:]
    if "." in steps or ".." in steps or not 1 <= int(match["port"] or 1) <= 65535:
        return False
    if not match["host"].startswith("["):
        return True
    try:  # A bracketed host is an IPv6 address, and has to be a whole one.
        ipaddress.IPv6Address(match["host"][1:-1])
    except ValueError:
        return False
    return True


def is_model(value):
    """Whether a value is a model ID that may be substituted as typed: letters and digits first,
    so it never reads as an option, then only what model IDs are made of."""
    return isinstance(value, str) and len(value) <= MODEL_LENGTH and MODEL.fullmatch(value) is not None


def is_label(text, limit):
    """A tab's name: short, visible characters on one line. Format characters are refused as
    well: two names that differ only by an invisible mark would read as the same tab."""
    return (isinstance(text, str) and len(text) <= limit and bool(text.strip())
            and all(category(char) not in {"Cc", "Cs", "Cf"} for char in text))


def document_bytes(document):
    return len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _multiline(value):
    # Browsers submit LF. Accept a Windows line ending, never a bare CR.
    return value.replace("\r\n", "\n") if isinstance(value, str) else value


def _bounded(value, limit, name):
    if len(value) > limit:
        raise ValueError(f"{name}不能超过 {limit} 个字符")
    if not is_plain(value):
        raise ValueError(f"{name}只能包含可见字符、换行和制表符")
    return value


def _label(value, limit, name):
    value = value.strip() if isinstance(value, str) else value
    if not is_label(value, limit):
        raise ValueError(f"{name}须为 1 至 {limit} 个可见字符")
    return value


def _distinct(names, message):
    seen = set()
    for name in names:
        if name.casefold() in seen:
            raise ValueError(message)
        seen.add(name.casefold())


class GuideBlock(Input):
    """One titled snippet a member may copy: a terminal command or a file's content."""
    # Snippets keep their indentation and their final newline. Keep Input's extra='forbid'.
    model_config = ConfigDict(str_strip_whitespace=False)
    title: str = Field(strict=True)
    content: str = Field(strict=True)

    @field_validator("title")
    @classmethod
    def bounded_title(cls, value):
        return _label(value, TITLE_LENGTH, "代码块标题")

    @field_validator("content", mode="before")
    @classmethod
    def normalize(cls, value):
        return _multiline(value)

    @field_validator("content")
    @classmethod
    def bounded_content(cls, value):
        if not value.strip():
            raise ValueError("代码块内容不能为空")
        return _bounded(value, BLOCK_LENGTH, "代码块")


class GuideSystem(Input):
    """An OS or shell of one client."""
    model_config = ConfigDict(str_strip_whitespace=False)
    name: str = Field(strict=True)
    blocks: list[GuideBlock] = Field(min_length=1, max_length=MAX_BLOCKS)

    @field_validator("name")
    @classmethod
    def bounded_name(cls, value):
        return _label(value, NAME_LENGTH, "系统名称")

    @model_validator(mode="after")
    def distinct_blocks(self):
        _distinct([block.title for block in self.blocks], "同一系统的代码块标题不能重复")
        return self


class GuideClient(Input):
    """A harness or CLI members may run against the group."""
    model_config = ConfigDict(str_strip_whitespace=False)
    name: str = Field(strict=True)
    systems: list[GuideSystem] = Field(min_length=1, max_length=MAX_SYSTEMS)

    @field_validator("name")
    @classmethod
    def bounded_name(cls, value):
        return _label(value, NAME_LENGTH, "客户端名称")

    @model_validator(mode="after")
    def distinct_systems(self):
        _distinct([system.name for system in self.systems], "同一客户端的系统名称不能重复")
        return self


class KeyGuide(Input):
    """What an editor saves. Two shapes share it: the notes alone, which is all an editor from
    before clients existed sends, and the whole document, which the current editor always sends
    complete. Part of the document is neither: a missing field must never pass for an older
    editor's request, which may only change notes that stand alone."""
    # Code snippets may start with indentation or end in a newline. Keep Input's extra='forbid'.
    model_config = ConfigDict(str_strip_whitespace=False)
    text: str = Field(strict=True)
    mode: Literal["append", "replace"] = "append"
    base_url: str = ""
    model: str = ""
    clients: list[GuideClient] = Field(default_factory=list, max_length=MAX_CLIENTS)

    @model_validator(mode="before")
    @classmethod
    def whole_document(cls, value):
        if isinstance(value, dict) and value.keys() != {"text"} and not FIELDS <= value.keys():
            raise ValueError("接入指南须完整提交说明、模式、接口地址、模型和客户端")
        return value

    @field_validator("text", mode="before")
    @classmethod
    def normalize(cls, value):
        return _multiline(value)

    @field_validator("text")
    @classmethod
    def bounded_plain_text(cls, value):
        value = _bounded(value, MAX_LENGTH, "接入指南")
        return value if value.strip() else ""

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        if not value:
            return ""  # Only the empty address is left out: the page then uses the one it was opened from.
        # Checked as typed, so nothing but a real address turns into that default. The address is
        # substituted into commands and configuration files, kept to be shown, never requested.
        if not is_base_url(value):
            raise ValueError("接口地址须为 http(s)://主机[:端口][/路径]，不含账号、参数或其他符号")
        return value.rstrip("/")

    @field_validator("model")
    @classmethod
    def valid_model(cls, value):
        if not value:
            return ""  # Only the empty ID is left out: the blocks then say which model to use.
        if not is_model(value):
            raise ValueError(f"模型 ID 只能包含字母、数字和 . _ : / -，以字母或数字开头，最多 {MODEL_LENGTH} 个字符")
        return value

    @model_validator(mode="after")
    def bounded_document(self):
        _distinct([client.name for client in self.clients], "客户端名称不能重复")
        if document_bytes(self.model_dump()) > MAX_DOCUMENT_BYTES:
            raise ValueError(f"接入指南整体过大，最多 {MAX_DOCUMENT_BYTES // 1024} KiB")
        return self

    @property
    def notes_alone(self):
        """Whether this is all an editor from before clients existed sends: the notes, and
        nothing about the document it cannot show."""
        return self.model_fields_set == {"text"}

    def stored(self):
        """What the store keeps for this input: nothing when there are neither notes nor
        clients (an address or a model with nowhere to put them is not a guide on its own), the
        notes alone as the first version kept them, or the whole document."""
        if not self.text and not self.clients:
            return None
        if not self.clients and not self.base_url and not self.model and self.mode == "append":
            return self.text
        return self.model_dump()


def served(saved):
    """The response for a stored guide. Notes alone keep the first version's shape."""
    return {"text": ""} if saved is None else {"text": saved} if isinstance(saved, str) else saved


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

    def raw(self, group_id):
        """Whatever the row holds, valid or not."""
        return self._store.get_setting(self._key(group_id))

    def read(self, group_id):
        """The stored guide, or None: the notes of a guide that is notes alone, or the document
        of a structured one. Whatever is no longer valid is served as absent."""
        value = self.raw(group_id)
        if isinstance(value, str):
            return value if is_guide(value) else None
        if not isinstance(value, dict):
            return None
        try:
            return KeyGuide.model_validate(value).model_dump()
        except ValidationError:
            return None

    def write(self, group_id, value):
        """Store a validated guide and return what was stored, None when it clears the row."""
        key = self._key(group_id)
        saved = value.stored()
        if saved is None:  # Clearing removes the row: an absent guide is an empty one.
            self._store.delete_setting(key)
        else:
            self._store.set_setting(key, saved)
        return saved


def install_key_guide_api(app, store, upstream, site, native_admin, native_user, limit):
    """Two native entry points behind the application's own identity checks: an
    administrator keeps a guide per group; a member reads the guide of the group their
    own key is bound to right now. The member never names a group. Notes alone are answered
    as {text}, a document as it was saved, to the administrator and the member alike."""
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
        return served(guides.read(group_id))

    @app.put(prefix + "/groups/{group_id}/key-guide")
    async def put_group_guide(value: KeyGuide, request: Request, group_id: positive_id, actor=Depends(native_admin)):
        limit(request, "native.key_guide", 30)
        await require_group(group_id)
        # An editor from before clients existed shows the notes alone: saving them would replace
        # a document it cannot show, clear or not. It may only change notes that stand alone.
        if value.notes_alone and isinstance(guides.raw(group_id), dict):
            raise HTTPException(409, "该分组的接入指南包含客户端配置，请刷新页面后用新版编辑器修改")
        saved = guides.write(group_id, value)
        # The guide is text for members, not an audit record: keep its size and shape, not its content.
        if saved is None:
            size = "cleared"
        elif isinstance(saved, str):
            size = f"length={len(saved)}"
        else:
            blocks = sum(len(system["blocks"]) for client in saved["clients"] for system in client["systems"])
            size = (f"length={len(saved['text'])} clients={len(saved['clients'])} blocks={blocks}"
                    f" bytes={document_bytes(saved)}")
        store.audit("native.key_guide", group_id, detail=f"actor={actor['id']} {size}")
        return served(saved)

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
        return served(guides.read(group_id) if group_id is not None else None)
