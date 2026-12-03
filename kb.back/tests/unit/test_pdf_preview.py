import hashlib
import tempfile
import unittest
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from ddf.application.exceptions import NotFoundError
from pydantic import ValidationError
from pypdf import PdfWriter

from src.application.auth.exceptions import PermissionDeniedError
from src.application.source_import import FilePreview, SourceId
from src.application.source_import_preview import (
    PdfPreviewError,
    PdfPreviewLimitError,
    PdfPreviewRequest,
    PdfPreviewUnavailableError,
    SourceFileChangedError,
    preview_pdf,
)
from src.application.source_import_scans import SavedScan
from src.infra.pdf_preview import LocalPdfPreviewer, PdfPreviewConfig, extract_pdf, read_source_pdf
from src.infra.source_import import SOURCE_DIRECTORIES, SourceImportConfig


def make_pdf() -> bytes:
    stream = b"BT /F1 12 Tf 72 720 Td (Hello <preview>) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = b"%PDF-1.4\n"
    offsets = []
    for number, item in enumerate(objects, start=1):
        offsets.append(len(content))
        content += f"{number} 0 obj\n".encode() + item + b"\nendobj\n"
    xref = len(content)
    content += b"xref\n0 6\n0000000000 65535 f \n"
    content += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return content + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


class PdfPreviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.base = Path(temporary.name)
        assert self.base.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
        self.addCleanup(temporary.cleanup)
        root = self.base / SOURCE_DIRECTORIES[SourceId.PETIN]
        root.mkdir()
        self.path = root / "sample.pdf"
        self.path.write_bytes(make_pdf())
        self.file = self.file_metadata()
        self.source = SourceImportConfig(root=self.base, organization_id=UUID(int=0))
        self.config = PdfPreviewConfig()
        self.auth = SimpleNamespace(
            is_admin=True,
            user=SimpleNamespace(id=uuid4(), organization_id=UUID(int=0)),
        )
        self.saved = SavedScan(
            scan_id=uuid4(),
            source_id=SourceId.PETIN,
            created_by=self.auth.user.id,
            created_at=datetime.now(UTC),
            files=[self.file],
        )
        self.repository = SimpleNamespace(read=AsyncMock(return_value=self.saved))

    def file_metadata(self):
        metadata = self.path.stat()
        return FilePreview(
            relative_path="sample.pdf",
            extension=".pdf",
            size_bytes=metadata.st_size,
            modified_at=datetime.fromtimestamp(metadata.st_mtime, UTC),
            action="article",
            reason="document",
        )

    def test_extract_text_and_escape_markdown(self):
        result = extract_pdf(make_pdf(), self.config)
        self.assertIn("Hello \\<preview\\>", result.markdown)
        self.assertEqual(result.page_count, 1)
        self.assertEqual(result.pages_without_text, [])
        self.assertEqual(result.sha256, hashlib.sha256(make_pdf()).hexdigest())

    def test_blank_page_is_reported(self):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        buffer = BytesIO()
        writer.write(buffer)
        result = extract_pdf(buffer.getvalue(), self.config)
        self.assertEqual(result.pages_without_text, [1])
        self.assertEqual(result.markdown, "")
        self.assertGreater(len(result.warnings), 1)

    def test_page_and_text_limits(self):
        with self.assertRaises(PdfPreviewLimitError):
            extract_pdf(make_pdf(), PdfPreviewConfig(max_characters=1))
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_blank_page(width=100, height=100)
        buffer = BytesIO()
        writer.write(buffer)
        with self.assertRaises(PdfPreviewLimitError):
            extract_pdf(buffer.getvalue(), PdfPreviewConfig(max_pages=1))

    def test_encrypted_pdf_is_rejected(self):
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.encrypt("test-password", algorithm="RC4-128")
        buffer = BytesIO()
        writer.write(buffer)
        with self.assertRaises(PdfPreviewError):
            extract_pdf(buffer.getvalue(), self.config)

    def test_read_only_and_changed_file(self):
        before = self.path.stat()
        content = read_source_pdf(self.source, SourceId.PETIN, self.file, self.config)
        self.assertEqual(content, make_pdf())
        self.assertEqual(self.path.stat().st_mtime_ns, before.st_mtime_ns)
        self.path.write_bytes(b"changed")
        with self.assertRaises(SourceFileChangedError):
            read_source_pdf(self.source, SourceId.PETIN, self.file, self.config)

    def test_path_validation_and_size_limit(self):
        for value in ("../sample.pdf", "/sample.pdf", "C:/sample.pdf", "a\\sample.pdf", ".", "a/./sample.pdf"):
            with self.assertRaises(ValidationError):
                PdfPreviewRequest(relative_path=value)
        with self.assertRaises(PdfPreviewLimitError):
            read_source_pdf(self.source, SourceId.PETIN, self.file, PdfPreviewConfig(max_bytes=1))

    def test_directory_link_is_rejected(self):
        with (
            patch("src.infra.pdf_preview.is_link", return_value=True),
            self.assertRaises(SourceFileChangedError),
        ):
            read_source_pdf(self.source, SourceId.PETIN, self.file, self.config)

    async def test_real_subprocess(self):
        result = await LocalPdfPreviewer(self.source, self.config).preview(SourceId.PETIN, self.file)
        self.assertIn("Hello \\<preview\\>", result.markdown)

    async def test_deleted_file_has_conflict(self):
        self.path.unlink()
        with self.assertRaises(SourceFileChangedError):
            await LocalPdfPreviewer(self.source, self.config).preview(SourceId.PETIN, self.file)

    async def test_invalid_pdf_has_controlled_error(self):
        self.path.write_bytes(b"This is not a PDF")
        with self.assertRaises(PdfPreviewError):
            await LocalPdfPreviewer(self.source, self.config).preview(SourceId.PETIN, self.file_metadata())

    async def test_successful_preview(self):
        content = extract_pdf(make_pdf(), self.config)
        renderer = SimpleNamespace(preview=AsyncMock(return_value=content))
        result = await preview_pdf(
            self.saved.scan_id,
            PdfPreviewRequest(relative_path="sample.pdf"),
            self.auth,
            organization_id=UUID(int=0),
            repository=self.repository,
            previewer=renderer,
        )
        self.assertEqual(result.title, "sample")
        self.assertEqual(result.scan_id, self.saved.scan_id)
        self.assertEqual(result.sha256, content.sha256)
        renderer.preview.assert_awaited_once_with(SourceId.PETIN, self.file)

    async def test_access_and_membership(self):
        renderer = SimpleNamespace(preview=AsyncMock())
        dto = PdfPreviewRequest(relative_path="other.pdf")
        with self.assertRaises(NotFoundError):
            await preview_pdf(
                self.saved.scan_id,
                dto,
                self.auth,
                organization_id=UUID(int=0),
                repository=self.repository,
                previewer=renderer,
            )
        self.auth.is_admin = False
        with self.assertRaises(PermissionDeniedError):
            await preview_pdf(
                self.saved.scan_id,
                dto,
                self.auth,
                organization_id=UUID(int=0),
                repository=self.repository,
                previewer=renderer,
            )
        renderer.preview.assert_not_awaited()

    async def test_other_organization_is_denied_before_read(self):
        self.auth.user.organization_id = uuid4()
        renderer = SimpleNamespace(preview=AsyncMock())
        with self.assertRaises(PermissionDeniedError):
            await preview_pdf(
                self.saved.scan_id,
                PdfPreviewRequest(relative_path="sample.pdf"),
                self.auth,
                organization_id=UUID(int=0),
                repository=self.repository,
                previewer=renderer,
            )
        self.repository.read.assert_not_awaited()
        renderer.preview.assert_not_awaited()

    async def test_incomplete_scan_and_non_pdf(self):
        renderer = SimpleNamespace(preview=AsyncMock())
        dto = PdfPreviewRequest(relative_path=self.file.relative_path)
        self.saved.status = "partial"
        with self.assertRaises(SourceFileChangedError):
            await preview_pdf(
                self.saved.scan_id,
                dto,
                self.auth,
                organization_id=UUID(int=0),
                repository=self.repository,
                previewer=renderer,
            )
        self.saved.status = "completed"
        self.file.extension = ".docx"
        with self.assertRaises(PdfPreviewError):
            await preview_pdf(
                self.saved.scan_id,
                dto,
                self.auth,
                organization_id=UUID(int=0),
                repository=self.repository,
                previewer=renderer,
            )
        renderer.preview.assert_not_awaited()

    async def test_timeout_stops_process(self):
        child = SimpleNamespace(
            returncode=None,
            communicate=AsyncMock(side_effect=TimeoutError()),
            kill=Mock(),
            wait=AsyncMock(),
        )
        with (
            patch("src.infra.pdf_preview.asyncio.create_subprocess_exec", return_value=child),
            self.assertRaises(PdfPreviewUnavailableError),
        ):
            await LocalPdfPreviewer(self.source, self.config).preview(SourceId.PETIN, self.file)
        child.kill.assert_called_once()
        child.wait.assert_awaited_once()

    async def test_invalid_worker_reply_is_controlled(self):
        child = SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(b"invalid JSON", None)),
        )
        with (
            patch("src.infra.pdf_preview.asyncio.create_subprocess_exec", return_value=child),
            self.assertRaises(PdfPreviewUnavailableError),
        ):
            await LocalPdfPreviewer(self.source, self.config).preview(SourceId.PETIN, self.file)
