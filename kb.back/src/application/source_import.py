from typing import Literal, Protocol

from datetime import datetime
from enum import StrEnum
from pathlib import PurePath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from src.application.auth.dtos import AuthUser
from src.application.auth.exceptions import PermissionDeniedError


class SourceId(StrEnum):
    PETIN = "petin-rd"


class PreviewDTO(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )


class ScanRequest(PreviewDTO):
    source_id: SourceId


class FilePreview(PreviewDTO):
    relative_path: str
    extension: str
    size_bytes: int
    modified_at: datetime
    action: Literal["article", "attachment", "skip"]
    reason: str


class ScanIssue(PreviewDTO):
    relative_path: str
    code: str


class ScanReport(PreviewDTO):
    source_id: SourceId
    status: Literal["completed", "partial", "failed"] = "completed"
    entries_seen: int = 0
    files: list[FilePreview] = Field(default_factory=list)
    issues: list[ScanIssue] = Field(default_factory=list)


def classify_file(
    name: str,
) -> tuple[Literal["article", "attachment", "skip"], str]:
    normalized = name.casefold()
    extension = PurePath(name).suffix.casefold()

    if (
        normalized in {"thumbs.db", "desktop.ini", ".ds_store"}
        or normalized.startswith("~$")
    ):
        return "skip", "service_file"

    if extension in {".doc", ".docx", ".pdf", ".rtf", ".txt"}:
        return "article", "document"

    if extension in {
        ".xls",
        ".xlsx",
        ".xlsm",
        ".ppt",
        ".pptx",
        ".vsd",
        ".vsdx",
        ".mpp",
    }:
        return "attachment", "standalone_attachment"

    return "skip", "unsupported_format"


class SourceScanner(Protocol):
    async def scan(self, source_id: SourceId) -> ScanReport: ...


async def scan_source(
    dto: ScanRequest,
    auth: AuthUser,
    *,
    scanner: SourceScanner,
    organization_id: UUID,
) -> ScanReport:
    if not auth.is_admin or auth.user.organization_id != organization_id:
        raise PermissionDeniedError(
            "Source import is not available for this account."
        )

    return await scanner.scan(dto.source_id)
