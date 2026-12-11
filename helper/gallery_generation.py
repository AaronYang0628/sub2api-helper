"""Generate a bounded static artwork fragment using an ordinary model API key.

Fragments are untrusted even after filtering. Display them only in an iframe
with an empty sandbox and a restrictive CSP; never insert them in the app DOM.
"""

import asyncio
import base64
import html
from html.parser import HTMLParser
import json
import re
import string
import time
import unicodedata
from urllib.parse import urlsplit

import httpx

from .benchmark import MAX_IMAGE_BYTES, _BodyLimit, _read_body, extract_content


MAX_HTML_BYTES = 128 * 1024
MAX_TEXT_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
# The status is already known once an error body is being read: this is its own deadline.
ERROR_BODY_TIMEOUT = 5
MAX_PROMPT_BYTES = 32_000
GENERATION_TIMEOUT = 240
LEGACY_OUTPUT_TOKENS = 8192
MAX_OUTPUT_TOKENS = 393216
# ``none`` is retired: a new request never sends it. A stored ``none`` is used as ``default``
# (the effort field is omitted) by helper.gallery before the request is built.
REASONING_EFFORTS = frozenset({"default", "minimal", "low", "medium", "high", "xhigh", "max"})
# Management diagnostics are built only from these characters (type names, status codes, counts).
DETAIL_CHARS = frozenset(string.ascii_letters + string.digits + " =,-_.:")

# The caller must put this policy on the surrounding srcdoc document, before
# the fragment. An empty iframe sandbox is an additional independent boundary.
ARTWORK_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "script-src 'none'; frame-src 'none'; connect-src 'none'; "
    "form-action 'none'; base-uri 'none'; object-src 'none'"
)

HTML_TAGS = set("div span p h1 h2 h3 h4 h5 h6 br hr section article header footer main aside figure figcaption pre code blockquote ul ol li dl dt dd strong b em i u s small sub sup time details summary table thead tbody tfoot tr th td colgroup col".split())
SVG_NAMES = {
    name.lower(): name for name in (
        "svg g defs symbol use path rect circle ellipse line polyline polygon "
        "text tspan textPath title desc linearGradient radialGradient stop "
        "clipPath mask pattern filter feGaussianBlur feOffset feBlend "
        "feColorMatrix feMerge feMergeNode feFlood feComposite "
        "animate animateTransform set"
    ).split()
}
ALLOWED_TAGS = HTML_TAGS | SVG_NAMES.keys() | {"img", "style"}
VOID_TAGS = {"br", "hr", "img", "col"}
SOURCE_VOID_TAGS = VOID_TAGS | {"area", "base", "embed", "input", "link", "meta", "param", "source", "track", "wbr"}
DOCUMENT_TAGS = {"html", "head", "body"}
LOCAL_REF = re.compile(r"#[A-Za-z_][A-Za-z0-9_.:-]{0,127}\Z")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,127}\Z")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TIMING = re.compile(r"(?:-?\d+(?:\.\d+)?(?:ms|s|min|h)?|indefinite)\Z", re.I)

CSS_PROPERTIES = set((
    "color opacity display visibility overflow overflow-x overflow-y position top right bottom left inset z-index float clear "
    "width height min-width min-height max-width max-height aspect-ratio box-sizing margin margin-top margin-right margin-bottom margin-left "
    "padding padding-top padding-right padding-bottom padding-left background background-color background-image background-size background-position "
    "background-repeat background-origin background-clip background-attachment background-blend-mode border border-width border-style border-color "
    "border-top border-right border-bottom border-left border-radius border-top-left-radius border-top-right-radius border-bottom-left-radius "
    "border-bottom-right-radius border-collapse border-spacing outline outline-width outline-style outline-color outline-offset box-shadow "
    "font font-family font-size font-style font-weight font-variant font-stretch line-height letter-spacing word-spacing text-align text-decoration "
    "text-decoration-color text-decoration-line text-decoration-style text-transform text-shadow text-indent text-overflow white-space word-break "
    "overflow-wrap vertical-align list-style list-style-type list-style-position table-layout content "
    "flex flex-basis flex-direction flex-flow flex-grow flex-shrink flex-wrap align-content align-items align-self justify-content justify-items "
    "justify-self place-content place-items place-self order gap row-gap column-gap grid grid-area grid-template grid-template-areas "
    "grid-template-columns grid-template-rows grid-auto-columns grid-auto-rows grid-auto-flow grid-column grid-column-start grid-column-end "
    "grid-row grid-row-start grid-row-end transform transform-origin transform-style perspective perspective-origin backface-visibility "
    "animation animation-name animation-duration animation-delay animation-timing-function animation-iteration-count animation-direction "
    "animation-fill-mode animation-play-state transition transition-property transition-duration transition-delay transition-timing-function "
    "filter backdrop-filter isolation mix-blend-mode object-fit object-position fill fill-opacity fill-rule stroke stroke-width stroke-opacity "
    "stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin clip-path mask stop-color stop-opacity"
).split())
CSS_FUNCTIONS = set((
    "rgb rgba hsl hsla hwb lab lch oklab oklch calc min max clamp var "
    "linear-gradient radial-gradient conic-gradient repeating-linear-gradient repeating-radial-gradient repeating-conic-gradient "
    "translate translatex translatey translatez translate3d scale scalex scaley scalez scale3d rotate rotatex rotatey rotatez rotate3d "
    "skew skewx skewy matrix matrix3d perspective cubic-bezier steps blur brightness contrast drop-shadow grayscale hue-rotate invert opacity saturate sepia"
).split())
SVG_ATTRIBUTES = {
    name.lower(): name for name in (
        "viewBox preserveAspectRatio x y x1 x2 y1 y2 cx cy r rx ry width height d points transform "
        "fill fill-opacity fill-rule stroke stroke-width stroke-opacity stroke-dasharray stroke-dashoffset stroke-linecap stroke-linejoin stroke-miterlimit "
        "opacity vector-effect paint-order pathLength text-anchor dominant-baseline alignment-baseline font-family font-size font-style font-weight "
        "letter-spacing word-spacing textLength lengthAdjust dx dy rotate gradientUnits gradientTransform spreadMethod offset stop-color stop-opacity "
        "clip-path clip-rule clipPathUnits mask maskUnits maskContentUnits patternUnits patternContentUnits patternTransform filter filterUnits "
        "primitiveUnits in in2 result stdDeviation mode type values operator k1 k2 k3 k4 flood-color flood-opacity color-interpolation-filters "
        "attributeName attributeType from to by dur begin end min max repeatCount repeatDur restart calcMode keyTimes keySplines additive accumulate"
    ).split()
}
ANIMATED_ATTRIBUTES = {
    "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry", "width", "height", "d", "points", "transform",
    "opacity", "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity", "stroke-dasharray", "stroke-dashoffset", "stop-color", "stop-opacity",
}
ANIMATION_TAGS = {"animate", "animatetransform", "set"}
ANIMATION_FIELDS = {"attributename", "attributetype", "from", "to", "by", "values", "dur", "begin", "end", "min", "max", "repeatcount", "repeatdur", "restart", "calcmode", "keytimes", "keysplines", "additive", "accumulate", "type", "fill"}


class GalleryGenerationError(RuntimeError):
    """A safe public error, without upstream bodies, URLs, or credentials."""


FAILURE_MESSAGES = {
    "key_lookup": "无法读取所选分组的有效模型 Key，请检查绑定、Key 状态与权限；本次未调用模型",
    "authentication": "模型网关拒绝鉴权或访问权限（HTTP 401/403），请检查所选分组的普通 API Key",
    "unavailable": "模型网关暂不可用（HTTP 503），请检查所选分组是否有可调度账号",
    "rate_limited": "模型网关限流或额度受限（HTTP 429），本次不会自动重试",
    "request_rejected": "模型网关拒绝请求，请检查模型名称、接口格式及参数",
    "request_invalid": "模型请求配置无法构造有效请求，本次未调用模型；请检查所选普通 API Key",
    "gateway": "模型网关返回错误或重定向，本次不会自动重试",
    "timeout": "模型生成等待超时，结果未确认，本次不会自动重试；可在分组配置中调整生成超时或降低思考强度",
    "connection": "无法连接模型网关或连接已中断，结果未确认，本次不会自动重试",
    "response_format": "模型网关已返回响应，但格式不兼容；请检查接口格式（Chat / Responses）",
    "response_too_large": "模型响应超过安全大小限制，未保存作品，本次不会自动重试",
    "artwork_invalid": "模型已返回内容，但作品超出安全限制或无法安全展示，本次不会自动重试",
    "artwork_empty": "模型返回了作品代码，但安全过滤后没有可展示的内容。若动画依赖 JavaScript 或 Canvas，请改用纯 CSS 或 SVG 动画；本次不会自动重试",
    "empty_output": "模型未返回可展示的正文或内嵌图片，可能只返回了思考内容或耗尽输出额度；本次不会自动重试",
    "output_truncated": "模型输出在到达长度上限时被截断，未得到可展示的作品；可降低思考强度、缩短提示词或更换模型，本次不会自动重试",
    "refused": "模型拒绝了本次创作请求，未返回作品；可调整提示词后再试，本次不会自动重试",
    "artwork_incomplete": "模型返回的作品代码不完整（代码块未闭合），可能已达到输出上限；可降低思考强度、缩短提示词或更换模型，本次不会自动重试",
}


def _bounded_detail(detail):
    """A diagnostic is short and made of allowlisted tokens: never prose, URLs or upstream text."""
    if isinstance(detail, str) and 0 < len(detail) <= 200 and not set(detail) - DETAIL_CHARS:
        return detail
    return None


ERROR_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
KEY_PREFIX = re.compile(r"sk-|ghp_|gho_|xox|AKIA|AIza|eyJ|pkcs8", re.I | re.ASCII)
TOKEN_CHARS = r"[A-Za-z0-9+/_=.\-]"
# A key prefix only counts at a word start, so "task-id" or "risk-based" stay readable.
KEY_LIKE = re.compile(rf"Bearer\s+{TOKEN_CHARS}+|(?<![A-Za-z0-9])(?:{KEY_PREFIX.pattern}){TOKEN_CHARS}{{4,}}|[a-f0-9]{{32,}}|{TOKEN_CHARS}{{48,}}", re.I | re.ASCII)
URL = re.compile(r'''(?:https?://|wss?://|www\.)[^\s"'，。；]+''', re.I)
EMAIL = re.compile(r"(?<![\w.!#$%&'*+/=?^`{|}~\-])[\w.!#$%&'*+/=?^`{|}~\-]+@[\w.\-]+\.[a-z]+", re.I | re.ASCII)
SUMMARY_KEYS = {"status", "type", "code", "message", "request_id", "retry_after", "elapsed_ms"}
# Rendered as nothing, yet classified as letters or symbols rather than marks or private use.
INVISIBLE = frozenset("ᅟᅠㅤﾠ⠀")


def _unrendered(char):
    # Sk covers the emoji modifiers (U+1F3FB-1F3FF): a swatch on its own, a splitter inside a token.
    category = unicodedata.category(char)
    return category[0] == "M" or category in {"Co", "Cn", "Sk"} or char in INVISIBLE


def _redact(text, *, api_key, host):
    # Normalize before matching so controls can't split a credential into seemingly safe parts.
    chars = [' ' if c.isspace() else c for c in text if c.isspace() or unicodedata.category(c) not in {"Cc", "Cf", "Cs"}]
    # Combining marks and other unrendered code points are not token characters either, so a
    # credential split by one would escape every pattern. Match credentials on the text without
    # them and cut each hit out of the real text, which keeps its marks everywhere else.
    visible = [i for i, c in enumerate(chars) if not _unrendered(c)]
    bare = ''.join(chars[i] for i in visible)
    patterns = [(re.compile(re.escape(api_key)), '<redacted>')] if api_key else []
    patterns.extend(((URL, '<url>'), (EMAIL, '<email>'), (KEY_LIKE, '<redacted>')))
    patterns.extend((re.compile(re.escape(name), re.I), '<host>') for name in {host.netloc, host.hostname}
                    if name and len(name) >= 4)
    # Mask the union of the sensitive spans: removing a long token first could otherwise
    # leave a URL's query or an email address's local part behind.
    spans = [(visible[m.start()], visible[m.end()-1] + 1, label)
             for pattern, label in patterns for m in pattern.finditer(bare)]
    if api_key:
        # A key echoed with blanks inside it is still the key: matching it on the text without
        # spaces lets the hit cover the blanks too. Ordinary prose keeps every space.
        solid = [i for i, c in enumerate(chars) if c != ' ' and not _unrendered(c)]
        tight = ''.join(chars[i] for i in solid)
        spans.extend((solid[m.start()], solid[m.end()-1] + 1, '<redacted>')
                     for m in re.finditer(re.escape(api_key), tight))
    kept, last = [], 0
    for start, end, label in sorted(spans, key=lambda span: (span[0], -span[1])):
        if start >= last:
            kept.extend(chars[last:start])
            kept.append(label)
        last = max(last, end)
    kept.extend(chars[last:])
    return ' '.join(''.join(kept).split())


def _safe_token(value):
    return (isinstance(value, str) and ERROR_TOKEN.fullmatch(value) and not URL.search(value)
            and not KEY_PREFIX.match(value) and not KEY_LIKE.search(value))


def _request_id(value):
    # Unlike message text, trace IDs are commonly 32 hex digits or 48–64 opaque characters.
    if isinstance(value, str) and REQUEST_ID.fullmatch(value) and not KEY_PREFIX.match(value):
        return value
    return None


def _valid_summary(value):
    if not isinstance(value, dict) or value.keys() != SUMMARY_KEYS:
        return None
    status, elapsed, retry = value['status'], value['elapsed_ms'], value['retry_after']
    if (type(status) is not int or not 100 <= status <= 599 or type(elapsed) is not int or elapsed < 0
            or (retry is not None and (type(retry) is not int or not 0 <= retry <= 9999999))
            or value['request_id'] != _request_id(value['request_id'])):
        return None
    for token in (value['type'], value['code']):
        if token is not None and not _safe_token(token):
            return None
    message = value['message']
    if message is not None and (not isinstance(message, str) or len(message) + len(value['type'] or '') + len(value['code'] or '') + 2 > 300
                                or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in message)):
        return None
    return dict(value)


async def _error_fields(response):
    """Read only a complete, uncompressed error envelope; never parse a prefix."""
    if response.headers.get('content-encoding', '').strip().lower() not in {'', 'identity'}:
        return {}
    try:
        length = response.headers.get('content-length')
        if length is not None:
            if not re.fullmatch(r'[0-9]+', length) or int(length) > MAX_ERROR_BYTES:
                return {}
            length = int(length)
        if response.is_stream_consumed:
            raw = response.content
        else:
            raw = bytearray()
            async for chunk in response.aiter_raw():
                if len(raw) + len(chunk) > MAX_ERROR_BYTES:
                    return {}
                raw.extend(chunk)
        if len(raw) > MAX_ERROR_BYTES or (length is not None and len(raw) != length):
            return {}
        body = json.loads(raw)
    except (ValueError, RecursionError, httpx.HTTPError, httpx.StreamError, OSError):
        return {}
    if isinstance(body, dict):
        if isinstance(body.get('error'), dict):
            return body['error']
        if type(body.get('code')) in (int, str) and 'message' in body:
            return {'code': body['code'], 'message': body['message']}
    return {}


def listed_efforts(message):
    """Recognize a whole enum rejection, not arbitrary words in a gateway's prose."""
    if not isinstance(message, str) or not 0 < len(message) <= 256:
        return []
    match = re.fullmatch(r'''['"`]?(?:reasoning_effort|reasoning\.effort)['"`]?\s+must be one of\s*:\s*(.+?)\.?''',
                         message.strip(), flags=re.IGNORECASE | re.ASCII)
    if not match:
        return []
    result = []
    for token in match[1].split(','):
        part = re.fullmatch(r'''(['"`]?)([a-z]+)\1''', token.strip())
        if not part or part[2] == 'default' or part[2] not in REASONING_EFFORTS:
            return []  # Unknown or incomplete lists are not actionable guidance.
        if part[2] not in result:
            result.append(part[2])
    return result


def _http_failure(response, fields, key, host, started, effort, api_format):
    def safe_for_request(value):
        return value and key not in value and not any(
            name and len(name) >= 4 and name.lower() in value.lower() for name in (host.netloc, host.hostname))

    def token(name):
        value = fields.get(name)
        if name == 'code' and type(value) is int and abs(value) < 10**12:
            value = str(value)
        return value if _safe_token(value) and safe_for_request(value) else None

    status = response.status_code
    kind, code, param = token('type'), token('code'), token('param')
    room = 300 - len(kind or '') - len(code or '') - 2
    message = fields.get('message')
    message = _redact(message, api_key=key, host=host)[:room] if isinstance(message, str) and room >= 20 else None
    # Even a placeholder can coincide with a literal request key or a short hostname.
    if not safe_for_request(message):
        message = None
    request_id = _request_id(response.headers.get('X-Client-Request-ID'))
    if not safe_for_request(request_id):
        request_id = None
    retry = response.headers.get('Retry-After', '')
    summary = {'status': status, 'type': kind, 'code': code, 'message': message or None, 'request_id': request_id,
               'retry_after': int(retry) if re.fullmatch(r'[0-9]{1,7}', retry) else None,
               'elapsed_ms': round((time.monotonic() - started) * 1000)}
    if effort != 'default' and status in (400, 422):
        wording = (message or '').lower()
        explicit = param and param.lower() in {'reasoning_effort', 'reasoning.effort'}
        allowed = listed_efforts(message) if message == fields.get('message') and (explicit or fields.get('param') is None) else []
        if explicit or allowed or (fields.get('param') is None and re.search(r'reasoning|effort|思考|推理', wording) and
                re.search(r'unsupported|not supported|does not support|invalid|unknown|not allowed|不支持|无效|未知|不允许|不合法', wording)):
            return UnsupportedReasoningEffort(status, summary, allowed)
    failure = {401: 'authentication', 403: 'authentication', 429: 'rate_limited', 503: 'unavailable'}.get(status)
    if failure is None:
        failure = 'request_rejected' if status in {400, 404, 405, 422} else 'gateway'
    return GenerationFailure(failure, f'http={status} effort={effort} format={api_format}', summary)


class GenerationFailure(GalleryGenerationError):
    """Only a fixed code ever becomes the public message.

    ``detail`` is a management-only diagnostic built from allowlisted tokens.
    ``summary`` is a management-only, bounded and redacted view of the gateway's
    error (status, type, code, request ID and a clipped message). Neither is
    part of the public message, and the portal never receives either.
    """

    def __init__(self, code, detail=None, summary=None):
        self.code = code if isinstance(code, str) and code in FAILURE_MESSAGES else "gateway"
        self.detail = _bounded_detail(detail)
        self.summary = _valid_summary(summary)
        super().__init__(FAILURE_MESSAGES[self.code])


def public_generation_error(error):
    if isinstance(error, GenerationFailure):
        return FAILURE_MESSAGES.get(error.code, FAILURE_MESSAGES["gateway"])
    if isinstance(error, UnsupportedReasoningEffort):
        return str(UnsupportedReasoningEffort())
    return None


def public_generation_detail(error):
    """The management-only diagnostic of our own failure types, or None.

    Like the public error, it is durable history: arbitrary exceptions are never
    consulted, even ones that happen to carry a ``detail`` attribute.
    """
    if isinstance(error, (GenerationFailure, UnsupportedReasoningEffort)):
        return _bounded_detail(error.detail)
    return None


def public_generation_summary(error):
    if isinstance(error, (GenerationFailure, UnsupportedReasoningEffort)):
        return _valid_summary(error.summary)
    return None


class UnsupportedReasoningEffort(GalleryGenerationError):
    """A fixed error for a rejected explicit effort request, never auto-retried."""

    def __init__(self, status=None, summary=None, allowed=None):
        self.allowed = allowed or []
        super().__init__("带思考力度设置的请求被模型或网关拒绝，请改用默认或检查接口，本次不会自动重试")
        self.detail = f"http={status}" if type(status) is int else None
        self.summary = _valid_summary(summary)


def _safe_css_value(value):
    value = re.sub(r"/\*.*?\*/", "", value, flags=re.S).strip()
    if not value or len(value) > 8192 or CONTROL.search(value) or any(char in value for char in "\\<>@{};"):
        return None
    # url() is useful for local SVG gradients, filters and clipping paths only.
    remaining = value
    for match in list(re.finditer(r"\burl\s*\(([^)]*)\)", value, re.I)):
        target = match.group(1).strip().strip("\"'")
        if not LOCAL_REF.fullmatch(target):
            return None
        remaining = remaining.replace(match.group(0), "", 1)
    for match in re.finditer(r"([A-Za-z_-][A-Za-z0-9_-]*)\s*\(", remaining):
        if match.group(1).lower() not in CSS_FUNCTIONS:
            return None
    # Reject unfinished functions/strings rather than relying on browser error
    # recovery to decide which subsequent declarations become part of a value.
    quote, depth = None, 0
    for char in value:
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return None
    return value if quote is None and depth == 0 else None


def _declarations(source):
    declarations = []
    for declaration in source.split(";"):
        name, separator, value = declaration.partition(":")
        name = name.strip().lower()
        if not separator or (name not in CSS_PROPERTIES and not re.fullmatch(r"--[a-z][a-z0-9-]{0,63}", name)):
            continue
        safe = _safe_css_value(value)
        if safe is not None:
            declarations.append(name + ":" + safe)
    return ";".join(declarations)


def _css_block_end(source, start):
    depth, quote = 1, None
    for index in range(start, len(source)):
        char = source[index]
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
            if depth > 8:
                return None
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _stylesheet(source, depth=0, keyframes=False):
    if depth > 4 or CONTROL.search(source) or any(char in source for char in "\\<>"):
        return ""
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    result, cursor = [], 0
    while cursor < len(source):
        opening = source.find("{", cursor)
        if opening < 0:
            break
        header = source[cursor:opening].strip()
        # Discard @import and other terminated at-statements before a rule.
        header = header.rsplit(";", 1)[-1].strip()
        closing = _css_block_end(source, opening + 1)
        if closing is None:
            break
        body = source[opening + 1:closing]
        if keyframes:
            valid = re.fullmatch(r"(?:from|to|\d+(?:\.\d+)?%)(?:\s*,\s*(?:from|to|\d+(?:\.\d+)?%))*", header, re.I)
            safe = _declarations(body) if valid else ""
        elif re.fullmatch(r"@(?:-webkit-)?keyframes\s+[A-Za-z_][A-Za-z0-9_-]{0,127}", header, re.I):
            safe = _stylesheet(body, depth + 1, keyframes=True)
        elif re.fullmatch(r"@media\s+[a-z0-9\s():.,/_-]{1,256}", header, re.I):
            safe = _stylesheet(body, depth + 1)
        elif header and not header.startswith("@") and re.fullmatch(r"[A-Za-z0-9_#.\s,:>*+~\[\]=\"'()|^-]{1,512}", header):
            safe = _declarations(body)
        else:
            safe = ""
        if safe:
            result.append(header + "{" + safe + "}")
        cursor = closing + 1
    return "".join(result)


def _inline_image(source):
    if not isinstance(source, str) or not source.lower().startswith("data:image/"):
        return None
    _, images, _ = extract_content({"choices": [{"message": {"content": [{"type": "image_url", "image_url": source}]}}]}, "chat")
    return images[0] if images and images[0]["src"].startswith("data:") else None


# Conservative structural check, not a browser/screenshot oracle. A safe CSS background or
# pseudo-element can be the entire picture even if the document contains no text or shapes.
_PAINT = re.compile(r'(?:^|[;{])(?:background(?:-[a-z-]+)?|border(?:-[a-z-]+)?|outline(?:-[a-z-]+)?|box-shadow|content|list-style(?:-[a-z-]+)?)\s*:', re.I)
_GRAPHIC = {'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'use', 'img', 'hr', 'li', 'details'}
_NONDISPLAY = {'defs', 'symbol', 'title', 'desc', 'pattern', 'mask', 'clippath', 'filter'}


class EmptyArtwork(ValueError):
    """Valid markup but no potentially visible content survived filtering."""


class _ArtworkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output, self.stack, self.blocked = [], [], []
        self.style, self.nodes = None, 0
        self.may_paint = False

    def handle_starttag(self, tag, attributes):
        self.nodes += 1
        if self.nodes > 8000:
            raise ValueError("Too many artwork elements")
        if self.blocked:
            if tag not in SOURCE_VOID_TAGS:
                self.blocked.append(tag)
            return
        if tag in DOCUMENT_TAGS:
            # The preview supplies its own document wrapper. Preserve a safe inline body
            # background on that body; otherwise a CSS-only scene can lose its entire canvas.
            if tag == 'body':
                style = _declarations(dict(attributes).get('style') or '')
                if style:
                    self.output.append('<style>body{' + style + '}</style>')
                    self.may_paint |= bool(_PAINT.search(style))
            return
        if tag not in ALLOWED_TAGS:
            if tag not in SOURCE_VOID_TAGS:
                self.blocked.append(tag)
            return
        if tag == "style":
            self.style = []
            return
        attrs = dict(attributes)
        if tag in ANIMATION_TAGS:
            target = attrs.get("attributename", "")
            if target not in ANIMATED_ATTRIBUTES or (tag == "animatetransform" and target != "transform"):
                self.blocked.append(tag)
                return
        safe_attrs = []
        for name, value in attributes:
            if value is None or len(value) > MAX_HTML_BYTES or CONTROL.search(value) or name.startswith("on"):
                continue
            rendered_name, safe = name, None
            if name in {"id", "class", "title", "role", "aria-label", "aria-hidden"}:
                safe = value[:1024]
            elif name == "style":
                safe = _declarations(value)
                if not _NONDISPLAY.intersection((*self.stack, tag)) and _PAINT.search(safe):
                    self.may_paint = True
            elif tag == "img" and name == "src":
                image = _inline_image(value)
                safe = image["src"] if image else None
            elif tag == "img" and name == "alt":
                safe = value[:1024]
            elif name in {"width", "height", "colspan", "rowspan"} and tag not in SVG_NAMES:
                safe = value if re.fullmatch(r"\d{1,5}(?:\.\d+)?%?", value) else None
            elif tag in SVG_NAMES and name in {"href", "xlink:href"}:
                safe = value if LOCAL_REF.fullmatch(value) else None
            elif tag == "svg" and name == "xmlns":
                safe = value if value == "http://www.w3.org/2000/svg" else None
            elif tag == "svg" and name == "xmlns:xlink":
                safe = value if value == "http://www.w3.org/1999/xlink" else None
            elif tag in SVG_NAMES and name in SVG_ATTRIBUTES:
                rendered_name = SVG_ATTRIBUTES[name]
                if tag in ANIMATION_TAGS and name in ANIMATION_FIELDS:
                    if name in {"begin", "end", "dur", "min", "max", "repeatdur"}:
                        safe = value if TIMING.fullmatch(value) else None
                    elif name == "attributename":
                        safe = value
                    elif name == "values":
                        values = [_safe_css_value(part) for part in value.split(";")]
                        safe = ";".join(values) if values and all(part is not None for part in values) else None
                    else:
                        safe = _safe_css_value(value)
                else:
                    safe = _safe_css_value(value)
            if safe is not None and safe != "":
                safe_attrs.append(rendered_name + '="' + html.escape(safe, quote=True) + '"')
        if tag == "img" and not any(value.startswith('src="') for value in safe_attrs):
            return
        if tag in _GRAPHIC and not _NONDISPLAY.intersection(self.stack):
            self.may_paint = True
        name = SVG_NAMES.get(tag, tag)
        self.output.append("<" + name + (" " + " ".join(safe_attrs) if safe_attrs else "") + ">")
        if tag not in VOID_TAGS:
            if len(self.stack) >= 128:
                raise ValueError("Artwork nesting is too deep")
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in SOURCE_VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.blocked:
            if tag in self.blocked:
                del self.blocked[len(self.blocked) - 1 - self.blocked[::-1].index(tag):]
            return
        if tag == "style" and self.style is not None:
            safe = _stylesheet("".join(self.style))
            if safe:
                self.output.append("<style>" + safe + "</style>")
                self.may_paint |= bool(_PAINT.search(safe))
            self.style = None
            return
        if tag in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            for opened in reversed(self.stack[index:]):
                self.output.append("</" + SVG_NAMES.get(opened, opened) + ">")
            del self.stack[index:]

    def handle_data(self, data):
        if self.blocked:
            return
        if self.style is not None:
            self.style.append(data)
        else:
            self.output.append(html.escape(data))
            if data.strip() and not _NONDISPLAY.intersection(self.stack):
                self.may_paint = True

    def fragment(self):
        for tag in reversed(self.stack):
            self.output.append("</" + SVG_NAMES.get(tag, tag) + ">")
        return "".join(self.output).strip()


class IncompleteArtwork(ValueError):
    """The closing fence never arrived and tags are still open: cut off mid-artwork."""


def _fenced_blocks(text):
    """Yield (body, closed) for each fenced block, in one linear pass over the lines.

    A fence opens on a line that starts with three backticks and closes on a line
    holding only three backticks, so backticks inside prose or attributes never
    pair up and no pattern can backtrack.
    """
    body = None
    for line in text.splitlines():
        stripped = line.strip()
        if body is None:
            if stripped.startswith("```"):
                body = []
        elif stripped == "```":
            yield "\n".join(body), True
            body = None
        else:
            body.append(line)
    if body is not None:
        yield "\n".join(body), False


def _artwork_source(text):
    """Return (markup, complete).

    The first fenced markup wins, whatever language tag it carries. Without one,
    a trailing fence that was never closed is still markup, but ``complete`` is
    False so an unfinished document can be told apart from a whole one.
    """
    source = text.strip().lstrip("\ufeff")
    for body, closed in _fenced_blocks(source):
        candidate = body.strip()
        if _looks_like_html(candidate):
            return candidate, closed
    return (source, True) if _looks_like_html(source) else (None, True)


def _looks_like_html(source):
    # Documents may open with comments, any doctype (SVG too) or an XML prolog.
    source = re.sub(r"\A\s*(?:(?:<!--.*?-->|<!doctype[^>]*>|<\?[^>]*\?>)\s*)*", "", source, flags=re.I | re.S)
    match = re.match(r"<([A-Za-z][A-Za-z0-9]*)\b", source)
    # Explicit drawing/script fragments are attempted markup too, even though they are dropped.
    return bool(match and match.group(1).lower() in ALLOWED_TAGS | DOCUMENT_TAGS | {'canvas', 'script'})


def sanitize_artwork(text):
    """Return a static fragment, or None when the output is ordinary text.

    Limits apply before and after parsing. Invalid/oversized artwork raises
    ValueError; it must not fall back to being rendered as unsanitized HTML.
    """
    if not isinstance(text, str):
        raise ValueError("Artwork must be text")
    source, complete = _artwork_source(text)
    if source is None:
        return None
    if len(source.encode("utf-8")) > MAX_HTML_BYTES:
        raise ValueError("Artwork exceeds the byte limit")
    parser = _ArtworkParser()
    parser.feed(source)
    parser.close()
    if not complete and parser.stack:
        raise IncompleteArtwork("Unclosed fence with open tags")
    content = parser.fragment()
    if len(content.encode("utf-8")) > MAX_HTML_BYTES:
        raise ValueError("Artwork exceeds the byte limit")
    if not parser.may_paint:
        raise EmptyArtwork("No visible artwork survived filtering")
    return content


def _raw_text(payload, api_format):
    texts = []

    def parts(content):
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") in {"text", "output_text"}:
                    if part.get("thought") is True:
                        # Reasoning is not the artwork; some gateways flag it this way.
                        continue
                    if not isinstance(part.get("text"), str):
                        raise ValueError("Invalid model text")
                    texts.append(part["text"])
        elif content is not None:
            raise ValueError("Invalid model content")

    if api_format == "chat":
        parts(payload["choices"][0]["message"].get("content"))
    else:
        for item in payload["output"]:
            if item.get("type") not in {"reasoning", "function_call", "image_generation_call"}:
                parts(item.get("content"))
    return "".join(texts)


# Everything a diagnostic may name. Types, statuses and reasons are allowlisted
# vocabularies and anything else is ``other``: upstream text, even an
# identifier-like finish reason, never reaches durable history as-is.
SHAPE_TYPES = frozenset({
    "message", "reasoning", "function_call", "function_call_output", "web_search_call", "web_search_call_result",
    "image_generation_call", "code_interpreter_call", "file_search_call", "mcp_call", "text", "output_text", "input_text",
    "refusal", "output_image", "input_image", "image_url", "other",
})
# Chat finish_reason and Responses status values of the common providers behind a gateway.
SHAPE_STATUS = frozenset({
    "stop", "length", "tool_calls", "function_call", "content_filter",
    "end_turn", "max_tokens", "stop_sequence", "pause_turn", "tool_use", "refusal",
    "queued", "in_progress", "completed", "incomplete", "failed", "cancelled",
})
SHAPE_REASONS = frozenset({"max_output_tokens", "content_filter"})


def _type_name(value):
    if isinstance(value, dict):
        kind = value.get("type")
        if isinstance(kind, str) and kind in SHAPE_TYPES:
            return kind
    return "other"


def _shape_names(values):
    """Distinct allowlisted type names, in order of appearance."""
    names = []
    for value in values:
        name = _type_name(value)
        if name not in names:
            names.append(name)
    return ",".join(names) or "-"


def _shape_token(value, allowed):
    return "-" if value is None else value if isinstance(value, str) and value in allowed else "other"


def _response_structure(payload, api_format):
    """Return (items, parts, finish, reason), or None when the envelope is unreadable."""
    try:
        items, parts, reason = [], [], None
        if api_format == "chat":
            choice = payload["choices"][0]
            message = choice["message"]
            content = message.get("content")
            items.append({"type": "message"} | message)
            if isinstance(content, str):
                parts.append({"type": "text"})
            elif content is not None:
                if not isinstance(content, list):
                    return None
                parts.extend(content)
            finish = choice.get("finish_reason")
        else:
            output = payload["output"]
            if not isinstance(output, list):
                return None
            items.extend(output)
            for item in items:
                content = item.get("content") if isinstance(item, dict) else None
                if isinstance(content, list):
                    parts.extend(content)
            finish = payload.get("status")
            details = payload.get("incomplete_details")
            if isinstance(details, dict):
                reason = details.get("reason")
        return items, parts, finish, reason
    except (TypeError, KeyError, IndexError, AttributeError):
        return None


def _response_shape(payload, api_format):
    """A bounded, allowlisted description of the envelope for administrators."""
    structure = _response_structure(payload, api_format)
    if structure is None:
        return f"{api_format} shape=unreadable"
    items, parts, finish, reason = structure
    thoughts = sum(isinstance(part, dict) and part.get("thought") is True for part in parts)
    return (f"{api_format} items={_shape_names(items)} parts={_shape_names(parts)} thought={thoughts} "
            f"status={_shape_token(finish, SHAPE_STATUS)} reason={_shape_token(reason, SHAPE_REASONS)}")[:200]


def _empty_reason(payload, api_format):
    """Why nothing displayable came back: a fixed code read from structure only."""
    structure = _response_structure(payload, api_format)
    if structure is not None:
        items, parts, finish, reason = structure
        types = {_type_name(value) for value in [*items, *parts]}
        if api_format == "chat":
            truncated = finish == "length"
            refused = finish == "content_filter" or "refusal" in types or bool(items[0].get("refusal"))
        else:
            truncated = finish == "incomplete" and reason in (None, "max_output_tokens")
            refused = "refusal" in types or (finish == "incomplete" and reason == "content_filter")
        if truncated:
            return "output_truncated"
        if refused:
            return "refused"
    return "empty_output"


def _result(payload, api_format):
    shape = _response_shape(payload, api_format)
    try:
        text = _raw_text(payload, api_format)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise GenerationFailure("response_format", shape) from None
    empty_artwork = False
    try:
        fragment = sanitize_artwork(text)
        if fragment is not None:
            result = {"kind": "html", "content": fragment, "mime": "text/html"}
            title = _artwork_title(fragment)
            if title:
                result["title"] = title
            return result
    except EmptyArtwork:
        # A valid inline image in a sibling response part can still be used, but the
        # source of an empty HTML shell must never be returned as a plaintext success.
        empty_artwork = True
    except IncompleteArtwork:
        raise GenerationFailure("artwork_incomplete", shape) from None
    except (ValueError, TypeError, RecursionError):
        raise GenerationFailure("artwork_invalid", shape) from None
    try:
        cleaned_text, media, _ = extract_content(payload, api_format, [MAX_IMAGE_BYTES])
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise GenerationFailure("response_format", shape) from None
    for image in media:
        if image["src"].startswith("data:"):
            return {"kind": "image", "content": image["src"], "mime": image["mime"]}
    if empty_artwork:
        raise GenerationFailure('artwork_empty', shape)
    if not cleaned_text.strip():
        raise GenerationFailure(_empty_reason(payload, api_format), shape)
    return {"kind": "text", "content": cleaned_text.encode("utf-8")[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore"), "mime": "text/plain"}


def _artwork_title(fragment):
    class TitleParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.capture, self.parts = None, []
            self.title, self.heading = "", ""

        def handle_starttag(self, tag, attrs):
            if self.capture is None and (tag == "title" or tag in {"h1", "h2", "h3", "h4", "h5", "h6"}):
                self.capture, self.parts = tag, []

        def handle_data(self, data):
            if self.capture:
                self.parts.append(data)

        def handle_endtag(self, tag):
            if tag == self.capture:
                value = re.sub(r"\s+", " ", CONTROL.sub("", "".join(self.parts))).strip()[:100]
                if tag == "title" and not self.title:
                    self.title = value
                elif tag != "title" and not self.heading:
                    self.heading = value
                self.capture = None

    parser = TitleParser()
    parser.feed(fragment)
    parser.close()
    return parser.title or parser.heading


def valid_output_budget(value):
    return value is None or (type(value) is int and 1 <= value <= MAX_OUTPUT_TOKENS)


async def generate_artwork(config, request, client=None):
    """Generate one artwork. No retries, redirects, tools, or external fetches.

    request supplies model, api_format (chat/responses), api_key and prompt.
    Optional reasoning_effort uses the standard gateway field for that protocol.
    The provider may map, ignore or reject explicit values. Default omits it.
    A retired ``none`` is rejected here before any network: the caller converts it.
    Neither the management key nor the helper session is used for model calls.
    """
    prompt, model, api_format, key = (getattr(request, name, None) for name in ('prompt', 'model', 'api_format', 'api_key'))
    effort = getattr(request, "reasoning_effort", "default")
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_BYTES
            or re.search(r"[\ud800-\udfff]", prompt) or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES):
        raise GenerationFailure("request_invalid", "config=prompt")
    if not isinstance(model, str) or not model.strip() or len(model) > 256 or re.search(r"[\ud800-\udfff]", model):
        raise GenerationFailure("request_invalid", "config=model")
    if not isinstance(api_format, str) or api_format not in {"chat", "responses"}:
        raise GenerationFailure("request_invalid", "config=format")
    if not isinstance(key, str) or not key.strip() or not key.isascii() or not key.isprintable() or key != key.strip():
        raise GenerationFailure("request_invalid", "config=key")
    if not isinstance(effort, str) or effort not in REASONING_EFFORTS:
        raise GenerationFailure("request_invalid", "config=effort")
    timeout = getattr(request, "timeout_seconds", None)
    if timeout is None:
        timeout = getattr(config, "gallery_timeout_seconds", GENERATION_TIMEOUT)
    if type(timeout) is not int or not 30 <= timeout <= 900:
        raise GenerationFailure("request_invalid", "config=timeout")
    # Older callers without the new setting retain their effective cap. Current
    # callers pass None explicitly for the gateway default.
    budget = getattr(request, "max_output_tokens", LEGACY_OUTPUT_TOKENS)
    if not valid_output_budget(budget):
        raise GenerationFailure("request_invalid", "config=budget")
    own = client is None
    client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    started, response = time.monotonic(), None
    body = {"model": model, "stream": False}
    if api_format == "chat":
        path = "/v1/chat/completions"
        body.update(messages=[{"role": "user", "content": prompt}])
        if budget is not None:
            body["max_tokens"] = budget
        if effort != "default":
            body["reasoning_effort"] = effort
    else:
        path = "/v1/responses"
        body.update(input=prompt)
        if budget is not None:
            body["max_output_tokens"] = budget
        if effort != "default":
            body["reasoning"] = {"effort": effort}
    try:
        async with asyncio.timeout(timeout):
            try:
                outgoing = httpx.Request("POST", config.sub2api_url.rstrip("/") + path,
                    headers={"Authorization": "Bearer " + key, "Accept": "application/json", "Accept-Encoding": "identity"},
                    json=body, extensions={"timeout": {"connect": 10, "read": timeout, "write": 15, "pool": 10}})
            except (ValueError, httpx.InvalidURL):
                raise GenerationFailure("request_invalid") from None
            response = await client.send(outgoing, stream=True, auth=None, follow_redirects=False)
            if not response.is_success:
                # A body that never ends must not hold the single generation slot until the
                # model timeout: keep the classification and give up on the optional message.
                try:
                    async with asyncio.timeout(ERROR_BODY_TIMEOUT):
                        fields = await _error_fields(response)
                except TimeoutError:
                    fields = {}
                raise _http_failure(response, fields, key, urlsplit(config.sub2api_url), started, effort, api_format)
            if response.headers.get("content-encoding", "").strip().lower() not in {"", "identity"}:
                raise GenerationFailure("response_format")
            mime = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
            limit = MAX_IMAGE_BYTES if mime.startswith("image/") else MAX_RESPONSE_BYTES
            raw = await _read_body(response, limit, [limit])
            if mime.startswith("image/"):
                image = _inline_image("data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii"))
                if not image:
                    raise GenerationFailure("artwork_invalid")
                result = {"kind": "image", "content": image["src"], "mime": image["mime"]}
            else:
                result = _result(json.loads(raw), api_format)
            result["latency_ms"] = round((time.monotonic() - started) * 1000)
            return result
    except (httpx.TimeoutException, TimeoutError):
        # Total deadline while reading an optional error body: the status is already known.
        if response is not None and not response.is_success:
            raise _http_failure(response, {}, key, urlsplit(config.sub2api_url), started, effort, api_format) from None
        raise GenerationFailure("timeout") from None
    except httpx.HTTPError:
        raise GenerationFailure("connection") from None
    except _BodyLimit:
        raise GenerationFailure("response_too_large") from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        raise GenerationFailure("response_format") from None
    finally:
        if response is not None:
            await response.aclose()
        if own:
            await client.aclose()
