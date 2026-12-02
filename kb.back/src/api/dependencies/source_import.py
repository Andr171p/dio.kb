from typing import Annotated

from functools import lru_cache

from fastapi import Depends

from src.api.dependencies.db import DBSession
from src.infra.database.repositories.source_import import SqlAlchemySourceScanRepository
from src.infra.source_import import LocalSourceScanner, SourceImportConfig


@lru_cache
def get_source_scanner() -> LocalSourceScanner:
    return LocalSourceScanner(SourceImportConfig())


SourceScannerDep = Annotated[LocalSourceScanner, Depends(get_source_scanner)]


def get_source_scan_repository(session: DBSession) -> SqlAlchemySourceScanRepository:
    return SqlAlchemySourceScanRepository(session)


SourceScanRepositoryDep = Annotated[
    SqlAlchemySourceScanRepository, Depends(get_source_scan_repository),
]
