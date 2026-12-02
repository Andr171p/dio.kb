import asyncio
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import UUID

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.application.source_import import (
    FilePreview,
    ScanIssue,
    ScanReport,
    SourceId,
    classify_file,
)

SOURCE_DIRECTORIES = {
    SourceId.PETIN: "ПетинРД",
}


class SourceImportConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KB_IMPORT_")

    root: Path
    organization_id: UUID
    max_entries: int = Field(default=20_000, ge=1, le=100_000)
    max_depth: int = Field(default=20, ge=1, le=100)
    time_budget_seconds: float = Field(default=30.0, gt=0, le=120)

    @field_validator("root")
    @classmethod
    def validate_root(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("KB_IMPORT_ROOT must be an absolute path")
        return value


def is_link(metadata: os.stat_result) -> bool:
    attributes = getattr(metadata, "st_file_attributes", 0)

    return stat.S_ISLNK(metadata.st_mode) or bool(
        attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class LocalSourceScanner:
    def __init__(self, config: SourceImportConfig) -> None:
        self.config = config

    async def scan(self, source_id: SourceId) -> ScanReport:
        return await asyncio.to_thread(self.scan_metadata, source_id)

    def scan_metadata(self, source_id: SourceId) -> ScanReport:
        report = ScanReport(source_id=source_id)
        root = self.config.root / SOURCE_DIRECTORIES[source_id]
        deadline = monotonic() + self.config.time_budget_seconds

        try:
            base = self.config.root.lstat()
        except OSError as exc:
            report.status = "failed"
            report.issues.append(
                ScanIssue(relative_path=".", code=type(exc).__name__)
            )
            return report

        if is_link(base) or not stat.S_ISDIR(base.st_mode):
            report.status = "failed"
            report.issues.append(
                ScanIssue(relative_path=".", code="invalid_source_root")
            )
            return report

        pending = [(root, 0)]

        while pending:
            if (
                monotonic() >= deadline
                or report.entries_seen >= self.config.max_entries
            ):
                report.status = "partial"
                report.issues.append(
                    ScanIssue(relative_path=".", code="scan_limit")
                )
                return report

            directory, depth = pending.pop()
            relative = directory.relative_to(root).as_posix()

            try:
                metadata = directory.lstat()

                if is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
                    report.status = "failed" if directory == root else "partial"
                    report.issues.append(
                        ScanIssue(
                            relative_path=relative,
                            code="directory_link_or_invalid",
                        )
                    )
                    continue

                with os.scandir(directory) as entries:
                    for entry in entries:
                        if (
                            monotonic() >= deadline
                            or report.entries_seen >= self.config.max_entries
                        ):
                            report.status = "partial"
                            report.issues.append(
                                ScanIssue(
                                    relative_path=relative,
                                    code="scan_limit",
                                )
                            )
                            return report

                        report.entries_seen += 1
                        child = self.inspect_entry(entry, root, depth, report)

                        if child is not None:
                            pending.append((child, depth + 1))

            except OSError as exc:
                report.status = "failed" if directory == root else "partial"
                report.issues.append(
                    ScanIssue(
                        relative_path=relative,
                        code=type(exc).__name__,
                    )
                )

        report.files.sort(key=lambda item: item.relative_path.casefold())
        return report

    def inspect_entry(
        self,
        entry: os.DirEntry[str],
        root: Path,
        depth: int,
        report: ScanReport,
    ) -> Path | None:
        path = Path(entry.path)
        relative = path.relative_to(root).as_posix()

        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            report.status = "partial"
            report.issues.append(
                ScanIssue(relative_path=relative, code=type(exc).__name__)
            )
            return None

        if is_link(info):
            report.status = "partial"
            report.issues.append(
                ScanIssue(relative_path=relative, code="link_skipped")
            )

        elif stat.S_ISDIR(info.st_mode):
            if depth >= self.config.max_depth:
                report.status = "partial"
                report.issues.append(
                    ScanIssue(relative_path=relative, code="depth_limit")
                )
            else:
                return path

        elif stat.S_ISREG(info.st_mode):
            action, reason = classify_file(entry.name)

            report.files.append(
                FilePreview(
                    relative_path=relative,
                    extension=path.suffix.casefold(),
                    size_bytes=info.st_size,
                    modified_at=datetime.fromtimestamp(info.st_mtime, UTC),
                    action=action,
                    reason=reason,
                )
            )

        else:
            report.status = "partial"
            report.issues.append(
                ScanIssue(relative_path=relative, code="special_file_skipped")
            )

        return None
