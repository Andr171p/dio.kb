import asyncio
import hashlib
import io
import json
import os
import stat
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.application.source_import import FilePreview, SourceId
from src.application.source_import_preview import (
    PdfContent,
    PdfPreviewError,
    PdfPreviewLimitError,
    PdfPreviewRequest,
    PdfPreviewUnavailableError,
    SourceFileChangedError,
)
from src.infra.source_import import SOURCE_DIRECTORIES, SourceImportConfig, is_link


class PdfPreviewConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PDF_PREVIEW_")

    max_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    max_pages: int = Field(default=100, ge=1)
    max_characters: int = Field(default=200_000, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0)


class _WorkerResult(BaseModel):
    content: PdfContent | None = None
    error_code: str | None = None
    message: str | None = None


class LocalPdfPreviewer:
    def __init__(self, source: SourceImportConfig, config: PdfPreviewConfig) -> None:
        self.source = source
        self.config = config
        self._slot = asyncio.Semaphore(1)

    async def preview(self, source_id: SourceId, file: FilePreview) -> PdfContent:
        payload = json.dumps(
            {
                "source": self.source.model_dump(mode="json"),
                "config": self.config.model_dump(mode="json"),
                "source_id": source_id.value,
                "file": file.model_dump(mode="json", by_alias=False),
            }
        ).encode("utf-8")

        async with self._slot:
            try:
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-B",
                    "-m",
                    "src.infra.pdf_preview",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
            except OSError as exc:
                raise PdfPreviewUnavailableError("Cannot start the PDF parser.") from exc

            try:
                output, _ = await asyncio.wait_for(
                    process.communicate(payload),
                    timeout=self.config.timeout_seconds,
                )
            except TimeoutError as exc:
                raise PdfPreviewUnavailableError("PDF preview timed out.") from exc
            finally:
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()

        if process.returncode != 0:
            raise PdfPreviewUnavailableError("PDF parser stopped unexpectedly.")
        try:
            result = _WorkerResult.model_validate_json(output)
        except ValueError as exc:
            raise PdfPreviewUnavailableError("Invalid response from the PDF parser.") from exc
        if result.content is not None:
            return result.content

        errors = {
            "pdf_preview_failed": PdfPreviewError,
            "source_file_changed": SourceFileChangedError,
            "pdf_preview_limit": PdfPreviewLimitError,
            "pdf_preview_unavailable": PdfPreviewUnavailableError,
        }
        exception = errors.get(result.error_code or "", PdfPreviewUnavailableError)
        raise exception(result.message or "The PDF parser returned no result.")


def source_pdf_path(source: SourceImportConfig, source_id: SourceId, relative_path: str) -> Path:
    relative = PdfPreviewRequest(relative_path=relative_path).relative_path
    root = source.root / SOURCE_DIRECTORIES[source_id]
    directory = source.root
    for part in (None, SOURCE_DIRECTORIES[source_id], *PurePosixPath(relative).parts[:-1]):
        if part is not None:
            directory /= part
        metadata = directory.lstat()
        if is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise SourceFileChangedError("Source directory is no longer available.")
    return root.joinpath(*PurePosixPath(relative).parts)


def read_source_pdf(
    source: SourceImportConfig,
    source_id: SourceId,
    file: FilePreview,
    config: PdfPreviewConfig,
) -> bytes:
    if file.extension.casefold() != ".pdf":
        raise PdfPreviewError("Only PDF files are supported.")
    if file.size_bytes > config.max_bytes:
        raise PdfPreviewLimitError("PDF exceeds the configured size limit.")

    path = source_pdf_path(source, source_id, file.relative_path)
    before = path.lstat()
    if is_link(before) or not stat.S_ISREG(before.st_mode):
        raise SourceFileChangedError("Source file is no longer a regular file.")
    if before.st_size != file.size_bytes or datetime.fromtimestamp(before.st_mtime, UTC) != file.modified_at:
        raise SourceFileChangedError("File metadata changed; run a new scan.")

    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(before, opened):
            raise SourceFileChangedError("File was replaced while opening it.")
        content = stream.read(config.max_bytes + 1)
        after = os.fstat(stream.fileno())

    current = path.lstat()
    if (
        not os.path.samestat(before, current)
        or is_link(current)
        or after.st_mtime_ns != before.st_mtime_ns
        or after.st_size != before.st_size
        or current.st_mtime_ns != before.st_mtime_ns
        or current.st_size != before.st_size
        or len(content) != before.st_size
    ):
        raise SourceFileChangedError("File changed during reading; run a new scan.")
    if len(content) > config.max_bytes:
        raise PdfPreviewLimitError("PDF exceeds the configured size limit.")
    return content


def extract_pdf(content: bytes, config: PdfPreviewConfig) -> PdfContent:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    if reader.is_encrypted:
        raise PdfPreviewError("Encrypted PDFs are not supported.")
    if not 0 < len(reader.pages) <= config.max_pages:
        raise PdfPreviewLimitError("PDF exceeds the configured page limit.")

    blocks = []
    missing = []
    characters = 0
    escapes = str.maketrans({char: "\\" + char for char in "\\`*_{}[]<>()#+.!|~-"})
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").replace("\x00", "").strip()
        characters += len(text)
        if characters > config.max_characters:
            raise PdfPreviewLimitError("Extracted text exceeds the configured limit.")
        if not text:
            missing.append(number)
            continue
        blocks.append(f"## Страница {number}\n\n{text.translate(escapes)}")

    warnings = ["Извлечён только текст: изображения, структура таблиц и оформление PDF не переносятся."]
    if missing:
        warnings.append("На некоторых страницах текст не извлечён. Проверьте, есть ли там сканы, требующие OCR.")
    return PdfContent(
        markdown="\n\n".join(blocks),
        page_count=len(reader.pages),
        pages_without_text=missing,
        sha256=hashlib.sha256(content).hexdigest(),
        warnings=warnings,
    )


def main() -> None:
    try:
        payload = json.loads(sys.stdin.buffer.read())
        source = SourceImportConfig.model_validate(payload["source"])
        config = PdfPreviewConfig.model_validate(payload["config"])
        file = FilePreview.model_validate(payload["file"])
        content = read_source_pdf(source, SourceId(payload["source_id"]), file, config)
        result = _WorkerResult(content=extract_pdf(content, config))
    except (PdfPreviewError, PdfPreviewLimitError, SourceFileChangedError, PdfPreviewUnavailableError) as exc:
        result = _WorkerResult(error_code=exc.error_code, message=exc.message)
    except FileNotFoundError:
        result = _WorkerResult(error_code="source_file_changed", message="Source file is missing; run a new scan.")
    except PermissionError:
        result = _WorkerResult(error_code="pdf_preview_unavailable", message="Read access to the source was denied.")
    except ModuleNotFoundError:
        result = _WorkerResult(
            error_code="pdf_preview_unavailable", message="The PDF parser dependency is unavailable."
        )
    except Exception:
        result = _WorkerResult(error_code="pdf_preview_failed", message="Cannot read or parse this PDF.")
    sys.stdout.buffer.write(result.model_dump_json(exclude_none=True).encode("utf-8"))


if __name__ == "__main__":
    main()
