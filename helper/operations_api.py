"""Operations cashbook: management writes and an independently gated portal view."""

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, Header, HTTPException, Path, Query, Request
from pydantic import Field

from .operations import Cashbook, CashbookError, Entry, EntryChange, EntryVoid
from .schemas import CostCategoryId, Input, SubscriptionPlatform
from .subscription_platforms import SUBSCRIPTION_PLATFORMS


class CategoryName(Input):
    name: str = Field(min_length=1, max_length=40)


class ReceiptCategory(Input):
    category: CostCategoryId
    subscription_platform: SubscriptionPlatform | None = None
    revision: int = Field(gt=0, strict=True)


class OrderReview(Input):
    reason: str = Field(min_length=1, max_length=200)


def install_operations_api(admin_api, portal_api, store, upstream, config_provider, admin, portal, module_access, limit):
    book = Cashbook(store, lambda: config_provider().sub2api_url, lambda: config_provider().timezone)

    async def bound_site():
        if not config_provider().sub2api_url:
            raise HTTPException(409, '请先连接 sub2api，再查看或记账')

    management = [Depends(admin), Depends(bound_site)]

    def month(period):
        return period or datetime.now(ZoneInfo(config_provider().timezone)).date().isoformat()[:7]

    async def checked(awaitable):
        try:
            return await awaitable
        except CashbookError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    def category_call(method, *args):
        try:
            return method(*args)
        except CashbookError as exc:
            raise HTTPException(exc.status, exc.detail) from None

    @admin_api.get('/operations/categories', dependencies=management)
    async def categories():
        return {'items': category_call(book.categories),
                'subscription_platforms': [{'id': key, 'name': name} for key, name in SUBSCRIPTION_PLATFORMS.items()]}

    @admin_api.post('/operations/categories', dependencies=management)
    async def add_category(value: CategoryName, request: Request):
        limit(request, 'operations.write', 30)
        return category_call(book.add_category, value.name)

    @admin_api.delete('/operations/categories/{category_id}', dependencies=management)
    async def deactivate_category(category_id: str, request: Request):
        limit(request, 'operations.write', 30)
        return category_call(book.deactivate_category, category_id)

    @admin_api.get('/operations', dependencies=management)
    async def operations(period: str | None = Query(None, max_length=7), page: int = Query(1, ge=1, le=100000),
                         page_size: int = Query(20, ge=1, le=100), include_voided: bool = False):
        return await checked(book.view(month(period), page, page_size, include_voided=include_voided))

    @admin_api.post('/operations/entries', dependencies=management)
    async def operation_create(value: Entry, request: Request, idempotency_key: str = Header(alias='Idempotency-Key', max_length=128)):
        limit(request, 'operations.write', 30)
        return await checked(book.create(value, idempotency_key))

    @admin_api.put('/operations/entries/{entry_id}', dependencies=management)
    async def operation_correct(value: EntryChange, request: Request, entry_id: int = Path(gt=0, lt=2**63)):
        limit(request, 'operations.write', 30)
        return await checked(book.update(entry_id, value))

    @admin_api.put('/operations/entries/{entry_id}/cost-category', dependencies=management)
    async def classify_cost(value: ReceiptCategory, request: Request, entry_id: int = Path(gt=0, lt=2**63)):
        limit(request, 'operations.write', 30)
        return await checked(book.classify_old_cost(entry_id, value.revision, value.category, value.subscription_platform))

    @admin_api.post('/operations/entries/{entry_id}/void', dependencies=management)
    async def operation_void(value: EntryVoid, request: Request, entry_id: int = Path(gt=0, lt=2**63)):
        limit(request, 'operations.write', 30)
        return await checked(book.void(entry_id, value))

    @admin_api.get('/operations/entries/{entry_id}/history', dependencies=management)
    async def operation_history(entry_id: int = Path(gt=0, lt=2**63)):
        return await checked(book.history(entry_id))

    @admin_api.post('/operations/orders/{order_id}/acknowledge', dependencies=management)
    async def operation_review(value: OrderReview, request: Request, order_id: int = Path(gt=0, lt=2**63)):
        limit(request, 'operations.write', 30)
        return await checked(book.acknowledge(order_id, value.reason))

    @admin_api.post('/operations/sync', dependencies=management)
    async def operation_sync(request: Request):
        limit(request, 'operations.sync', 3)
        return await checked(book.sync(upstream))

    @portal_api.get('/operations')
    async def portal_operations(period: str | None = Query(None, max_length=7), page: int = Query(1, ge=1, le=100000),
                                page_size: int = Query(20, ge=1, le=100), identity=Depends(portal)):
        module_access('operations', identity)
        # The embedded page never receives management fields, even for administrators.
        return await checked(book.view(month(period), page, page_size, public=True))

    from .bill_import import install_bill_import
    install_bill_import(admin_api, book, admin, bound_site, limit)
    return book
