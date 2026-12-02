from uuid import UUID

from fastapi import APIRouter

from src.api.dependencies.auth import CurrentAdmin
from src.api.dependencies.db import DBSession
from src.api.dependencies.source_import import SourceScannerDep, SourceScanRepositoryDep
from src.application import source_import_scans as scans
from src.application.source_import import ScanRequest

router = APIRouter(prefix="/source-import", tags=["Source import"])


@router.post("/scan", response_model=scans.SavedScan)
async def scan(
    dto: ScanRequest,
    auth: CurrentAdmin,
    scanner: SourceScannerDep,
    repository: SourceScanRepositoryDep,
    uow: DBSession,
) -> scans.SavedScan:
    return await scans.create_scan(
        dto,
        auth,
        scanner=scanner,
        organization_id=scanner.config.organization_id,
        repository=repository,
        uow=uow,
    )


@router.get("/scans/{scan_id}", response_model=scans.SavedScan)
async def get_scan(
    scan_id: UUID,
    auth: CurrentAdmin,
    scanner: SourceScannerDep,
    repository: SourceScanRepositoryDep,
) -> scans.SavedScan:
    return await scans.get_scan(
        scan_id,
        auth,
        organization_id=scanner.config.organization_id,
        repository=repository,
    )
