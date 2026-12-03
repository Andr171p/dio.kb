from typing import Protocol

from datetime import UTC, datetime
from uuid import UUID, uuid7

from ddf.application.exceptions import NotFoundError
from ddf.application.uow import UnitOfWork

from src.application.auth.dtos import AuthUser
from src.application.auth.exceptions import PermissionDeniedError
from src.application.source_import import ScanReport, ScanRequest, SourceScanner, scan_source


class SavedScan(ScanReport):
    scan_id: UUID
    created_by: UUID
    created_at: datetime


class SourceScanRepository(Protocol):
    async def create(self, scan: SavedScan, *, organization_id: UUID) -> None: ...

    async def read(self, scan_id: UUID, *, organization_id: UUID) -> SavedScan | None: ...


async def create_scan(
    dto: ScanRequest,
    auth: AuthUser,
    *,
    scanner: SourceScanner,
    organization_id: UUID,
    repository: SourceScanRepository,
    uow: UnitOfWork,
) -> SavedScan:
    report = await scan_source(
        dto, auth, scanner=scanner, organization_id=organization_id,
    )
    saved = SavedScan(
        scan_id=uuid7(),
        created_by=auth.user.id,
        created_at=datetime.now(UTC),
        **report.model_dump(by_alias=False),
    )
    await repository.create(saved, organization_id=auth.user.organization_id)
    await uow.commit()
    return saved


async def get_scan(
    scan_id: UUID,
    auth: AuthUser,
    *,
    organization_id: UUID,
    repository: SourceScanRepository,
) -> SavedScan:
    if not auth.is_admin or auth.user.organization_id != organization_id:
        raise PermissionDeniedError("Source import is not available for this account.")

    saved = await repository.read(scan_id, organization_id=auth.user.organization_id)
    if saved is None:
        raise NotFoundError("Scan not found.")
    return saved
