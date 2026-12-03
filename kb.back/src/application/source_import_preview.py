from typing import Protocol

from http import HTTPStatus
from pathlib import PurePosixPath, PureWindowsPath
from uuid import UUID

from ddf.application.exceptions import ApplicationError, NotFoundError
from pydantic import Field, field_validator

from src.application.auth.dtos import AuthUser
from src.application.source_import import FilePreview, PreviewDTO, SourceId
from src.application.source_import_scans import SourceScanRepository, get_scan


class PdfPreviewError(ApplicationError):
    status_code = HTTPStatus.UNPROCESSABLE_ENTITY
    error_code = "pdf_preview_failed"


class SourceFileChangedError(ApplicationError):
    status_code = HTTPStatus.CONFLICT
    error_code = "source_file_changed"


class PdfPreviewLimitError(ApplicationError):
    status_code = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    error_code = "pdf_preview_limit"


class PdfPreviewUnavailableError(ApplicationError):
    status_code = HTTPStatus.SERVICE_UNAVAILABLE
    error_code = "pdf_preview_unavailable"


class PdfPreviewRequest(PreviewDTO):
    relative_path: str = Field(min_length=1, max_length=1024)

    @field_validator("relative_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if (
            not path.parts
            or path.is_absolute()
            or PureWindowsPath(value).drive
            or any(part in {"..", "."} for part in path.parts)
            or path.as_posix() != value
            or any(char in value for char in ("\\", ":", "\x00"))
        ):
            raise ValueError("A canonical relative path from the scan is required")
        return value


class PdfContent(PreviewDTO):
    markdown: str
    page_count: int = Field(ge=1)
    pages_without_text: list[int]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    warnings: list[str]


class PdfPreview(PdfContent):
    scan_id: UUID
    relative_path: str
    title: str


class PdfPreviewer(Protocol):
    async def preview(self, source_id: SourceId, file: FilePreview) -> PdfContent: ...


async def preview_pdf(
    scan_id: UUID,
    dto: PdfPreviewRequest,
    auth: AuthUser,
    *,
    organization_id: UUID,
    repository: SourceScanRepository,
    previewer: PdfPreviewer,
) -> PdfPreview:
    saved = await get_scan(
        scan_id,
        auth,
        organization_id=organization_id,
        repository=repository,
    )
    if saved.status != "completed":
        raise SourceFileChangedError("Run a complete scan before requesting a preview.")

    file = next((item for item in saved.files if item.relative_path == dto.relative_path), None)
    if file is None:
        raise NotFoundError("File not found in this scan.")
    if file.action != "article" or file.extension.casefold() != ".pdf":
        raise PdfPreviewError("Only PDF document previews are supported.")

    content = await previewer.preview(saved.source_id, file)
    return PdfPreview(
        scan_id=saved.scan_id,
        relative_path=file.relative_path,
        title=PurePosixPath(file.relative_path).stem,
        **content.model_dump(by_alias=False),
    )
