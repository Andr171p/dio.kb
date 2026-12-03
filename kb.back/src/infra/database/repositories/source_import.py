from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.source_import_scans import SavedScan
from src.infra.database.models.source_import import SourceScanOrm


class SqlAlchemySourceScanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, scan: SavedScan, *, organization_id: UUID) -> None:
        row = SourceScanOrm(
            id=scan.scan_id,
            organization_id=organization_id,
            created_by=scan.created_by,
            created_at=scan.created_at,
            report=scan.model_dump(
                mode="json",
                by_alias=False,
                exclude={"scan_id", "created_by", "created_at"},
            ),
        )
        self.session.add(row)
        await self.session.flush()

    async def read(self, scan_id: UUID, *, organization_id: UUID) -> SavedScan | None:
        row = await self.session.scalar(
            select(SourceScanOrm).where(
                SourceScanOrm.id == scan_id,
                SourceScanOrm.organization_id == organization_id,
            )
        )
        if row is None:
            return None
        return SavedScan(
            scan_id=row.id,
            created_by=row.created_by,
            created_at=row.created_at,
            **row.report,
        )
