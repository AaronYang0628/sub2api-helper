"""Execution-log reads and soft archiving, installed on the admin router by the app.

The legacy contract is unchanged: a bare GET without any query parameter still answers the
plain array of the newest 200 current rows. Pagination, the archived view and the archive
preview are strictly opt-in query parameters, and archiving is the only write.
"""

from fastapi import Depends, HTTPException, Query, Request
from pydantic import Field

from .schemas import Input
from .store import AuditArchiveConflict


class ArchiveConfirmation(Input):
    """The snapshot head plus the exact counts the administrator confirmed in the dialog."""
    max_id: int = Field(gt=0, lt=2**63, strict=True)
    pending: int = Field(ge=0, le=2**63 - 1, strict=True)
    failed: int = Field(ge=0, le=2**63 - 1, strict=True)
    warning: int = Field(ge=0, le=2**63 - 1, strict=True)


def install_audit_api(admin_api, store, admin, limit):
    """Register GET /audit, GET /audit/archive/preview and POST /audit/archive."""

    @admin_api.get("/audit", dependencies=[Depends(admin)])
    async def audit(page: int | None = Query(default=None, ge=1, le=100000),
                    page_size: int | None = Query(default=None, ge=1, le=100),
                    max_id: int | None = Query(default=None, ge=1, le=2**63 - 1),
                    archived: bool | None = Query(default=None)):
        view = archived is True
        if page is None and page_size is None and max_id is None and archived is None:
            return store.audits(200)
        return store.audits_page(page=page or 1, page_size=page_size or 20, max_id=max_id, archived=view)

    @admin_api.get("/audit/archive/preview", dependencies=[Depends(admin)])
    async def audit_archive_preview(max_id: int = Query(ge=1, le=2**63 - 1)):
        # Read-only: the confirmation dialog quotes these exact counts, and POST /audit/archive
        # re-verifies them inside the transaction that moves the boundary.
        return store.audit_archive_preview(max_id)

    @admin_api.post("/audit/archive", dependencies=[Depends(admin)])
    async def audit_archive(value: ArchiveConfirmation, request: Request):
        limit(request, "audit.archive", 30)
        try:
            return store.archive_audits(value.max_id, pending=value.pending,
                                        failed=value.failed, warning=value.warning)
        except AuditArchiveConflict as exc:
            raise HTTPException(409, str(exc)) from None
