"""A site's editable first-use handbook. The reader never needs a model key or usage log."""

import hashlib
import json
import re
from pathlib import Path

from fastapi import Depends, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from . import assets
from pydantic import Field, ValidationError, field_validator, model_validator

from .guide_images import GuideStep, image_references
from .key_guides import document_bytes, is_base_url, is_label
from .schemas import Input
from .upstream import UpstreamError


BUILT_IN = ('keys', 'topup', 'status', 'models', 'errors')
CUSTOM_ID = re.compile(r'c[0-9a-f]{8}')
MAX_CHAPTERS = 12


class Chapter(Input):
    # The five built-ins keep their ids (their links depend on them); added chapters get an opaque one.
    id: str = Field(strict=True)
    title: str = Field(strict=True)
    steps: list[GuideStep] = Field(min_length=1, max_length=12)

    @field_validator('id')
    @classmethod
    def known_id(cls, value):
        if value not in BUILT_IN and not CUSTOM_ID.fullmatch(value):
            raise ValueError('章节编号无效')
        return value

    @field_validator('title')
    @classmethod
    def title_text(cls, value):
        if not is_label(value, 60):
            raise ValueError('章节标题须为 1 至 60 个可见字符')
        return value


class Handbook(Input):
    chapters: list[Chapter] = Field(min_length=1, max_length=MAX_CHAPTERS)
    status_url: str = Field(strict=True)

    @field_validator('status_url')
    @classmethod
    def valid_status_page(cls, value):
        if value and not (value.startswith('https://') and is_base_url(value)):
            raise ValueError('状态页须为 HTTPS 地址，不含账号、查询参数或片段')
        return value

    @model_validator(mode='after')
    def complete(self):
        if len({c.id for c in self.chapters}) != len(self.chapters):
            raise ValueError('章节不能重复')
        if document_bytes(self.model_dump()) > 60 * 1024:
            raise ValueError('文字与图片引用合计不能超过 60 KiB')
        return self


DEFAULT = Handbook.model_validate_json(Path(__file__).with_name('guide-content.json').read_bytes()).model_dump()


def handbook_scope(site):
    address = (site or '').strip().rstrip('/')
    return 'onboarding:' + hashlib.sha256(address.encode()).hexdigest() if address else None


def read_handbook(store, key):
    saved = store.get_setting(key)
    if saved is None:
        return DEFAULT
    try:
        return Handbook.model_validate(saved).model_dump()
    except ValidationError:
        raise HTTPException(409, '已保存的使用前必读格式不兼容，请检查版本') from None


PICTURE_CACHE = 'private, max-age=31536000, immutable'


def tag_matches(header, tag):
    return bool(header) and (header.strip() == '*' or any(item.strip().removeprefix('W/') == tag for item in header.split(',')))


def revalidated(request, payload):
    """The guide text, tagged by its whole body: unchanged answers 304, and every request is still authorized."""
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    tag = '"' + hashlib.sha256(body.encode()).hexdigest() + '"'
    headers = {'ETag': tag, 'Cache-Control': 'private, no-cache'}
    if tag_matches(request.headers.get('if-none-match'), tag):
        return Response(status_code=304, headers=headers)
    return JSONResponse(payload, headers=headers)


def picture(request, images, scope, image_id, read):
    """An upload is immutable under its random id, so the browser may keep it; authorization still runs first."""
    headers = {'ETag': '"' + image_id + '"', 'Cache-Control': PICTURE_CACHE}
    if tag_matches(request.headers.get('if-none-match'), headers['ETag']) and images.stat(scope, image_id) is not None:
        return Response(status_code=304, headers=headers)
    return JSONResponse(read(), headers=headers)


def revision(scope, document, public):
    # A draft opened before publication must not be saved to a now-public audience.
    body = json.dumps([public, document], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return '"' + hashlib.sha256((scope + ':' + body).encode()).hexdigest() + '"'


def site_links(origin, options, standard, catalog):
    # Never copy links from the enclosing iframe's query or forward its authentication parameters.
    if not origin:
        return {}
    paths = {'keys': '/keys'}
    if options.get('channel_monitor_enabled') is True:
        paths['status'] = '/monitor'
    if catalog and options.get('catalog_menu'):
        paths['models'] = '/custom/sub2api-helper-catalog'
    if standard:
        paths['redeem'] = '/redeem'
        if options.get('payment_enabled') is True and options.get('payment_balance_disabled') is False:
            paths['topup'] = '/purchase'
        if options.get('allow_user_view_error_requests') is True:
            paths['errors'] = '/usage'
    return {name: origin + path for name, path in paths.items()}


def guide_options(settings, role):
    """Only boolean availability hints, never administrator settings or menu URLs."""
    fields = ('channel_monitor_enabled', 'payment_enabled', 'payment_balance_disabled', 'allow_user_view_error_requests')
    result = {name: settings[name] for name in fields if type(settings.get(name)) is bool}
    menus = settings.get('custom_menu_items')
    result['catalog_menu'] = isinstance(menus, list) and any(
        isinstance(item, dict) and item.get('id') == 'sub2api-helper-catalog'
        and item.get('visibility') in ('user', role) for item in menus)
    return result


def install_onboarding_api(app, admin_api, portal_api, store, images, upstream, site, origin,
                           admin, portal, module_access, current_modules, limit, current_accent):
    def scope():
        key = handbook_scope(site())
        if not key:
            raise HTTPException(503, '请先连接 sub2api，再编辑使用前必读')
        return key

    def referenced_image(key, image_id):
        if image_id not in image_references(read_handbook(store, key)):
            raise HTTPException(404, '图片不存在')
        return images.read(key, image_id)

    def referenced_image_ok(key, image_id):
        if image_id not in image_references(read_handbook(store, key)):
            raise HTTPException(404, '图片不存在')

    def public_scope():
        # This is a separate, local-only reader, not a fallback for an expired portal session.
        # current_modules checks the grant, the site's binding, and the menu's state and placement.
        if not current_modules().guide_public:
            raise HTTPException(404, '本站未开放免登录阅读')
        return scope()

    @app.get('/_helper/guide')
    async def public_page():
        public_scope()
        return HTMLResponse(assets.rewrite(Path(__file__).with_name('public-guide.html').read_text(), current_accent()))

    @app.get('/_helper/api/public/guide')
    async def public_guide(request: Request):
        key = public_scope()
        parent = origin()
        return revalidated(request, {'document': read_handbook(store, key), 'login_url': parent + '/login' if parent else ''})

    @app.get('/_helper/api/public/guide/images/{image_id}')
    async def public_image(image_id: str, request: Request):
        key = public_scope()
        referenced_image_ok(key, image_id)
        return picture(request, images, key, image_id, lambda: referenced_image(key, image_id))

    @admin_api.get('/guide', dependencies=[Depends(admin)])
    async def edit_guide(response: Response):
        key = scope()
        document = read_handbook(store, key)
        public = current_modules().guide_public
        response.headers['ETag'] = revision(key, document, public)
        return {'document': document, 'defaults': DEFAULT, 'guide_public': public}

    @admin_api.put('/guide', dependencies=[Depends(admin)])
    async def save_guide(value: Handbook, request: Request, response: Response, if_match: str = Header(default='')):
        limit(request, 'guide.save', 30)
        key = scope()
        # No await between the revision check and the atomic update. A previous site's edit cannot apply here.
        public = current_modules().guide_public
        if if_match != revision(key, read_handbook(store, key), public):
            raise HTTPException(409, '教程内容或免登录访问设置已更改，请重新打开编辑器后再保存')
        document = value.model_dump()
        images.save(key, None if document == DEFAULT else document)
        store.audit('guide.save', 'guide', detail=f'steps={sum(len(c.steps) for c in value.chapters)}')
        response.headers['ETag'] = revision(key, document, public)
        return {'document': document}

    @admin_api.post('/guide/images', dependencies=[Depends(admin)])
    async def upload_image(request: Request):
        limit(request, 'guide.upload', 30)
        key = scope()
        result = await images.upload(request, key)
        stat = images.stat(key, result['id']) or {}
        store.audit('guide.upload', 'guide', detail=f"width={stat.get('width')}, height={stat.get('height')}, bytes={stat.get('bytes')}")
        return result

    @admin_api.get('/guide/images/{image_id}', dependencies=[Depends(admin)])
    async def preview_image(image_id: str, request: Request):
        key = scope()
        return picture(request, images, key, image_id, lambda: images.read(key, image_id))

    @portal_api.get('/guide')
    async def get_guide(request: Request, identity=Depends(portal)):
        module_access('guide', identity)
        key = scope()
        try:
            standard = await upstream.standard_user_mode(identity['token'], identity['profile']['id'])
        except UpstreamError:
            standard = False  # Show the instructions without speculative shortcuts.
        if key != scope():
            raise HTTPException(409, '站点已更改，请重新进入')
        flags = module_access('guide', identity)
        show_catalog = flags['catalog'] and (flags['visibility']['catalog'] == 'user' or identity['profile']['role'] == 'admin')
        return revalidated(request, {'document': read_handbook(store, key), 'links': site_links(origin(), identity['guide_options'], standard, show_catalog)})

    @portal_api.get('/guide/images/{image_id}')
    async def get_image(image_id: str, request: Request, identity=Depends(portal)):
        module_access('guide', identity)
        key = scope()
        referenced_image_ok(key, image_id)
        return picture(request, images, key, image_id, lambda: referenced_image(key, image_id))
