import asyncio
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from pydantic import ValidationError

from src.application.auth.exceptions import PermissionDeniedError
from src.application.source_import import (
    ScanRequest,
    SourceId,
    classify_file,
    scan_source,
)
from src.infra.source_import import (
    SOURCE_DIRECTORIES,
    LocalSourceScanner,
    SourceImportConfig,
    is_link,
)


class SourceImportTests(unittest.TestCase):
    def make_scanner(self, root, **limits):
        return LocalSourceScanner(
            SourceImportConfig(
                root=root,
                organization_id=UUID(int=0),
                **limits,
            )
        )

    def test_classification(self):
        for name, action in [
            ("guide.DOCX", "article"),
            ("guide.doc", "article"),
            ("guide.pdf", "article"),
            ("table.xlsm", "attachment"),
            ("slides.pptx", "attachment"),
            ("diagram.vsdx", "attachment"),
            ("video.mp4", "skip"),
            ("backup.dt", "skip"),
            ("task.epf", "skip"),
            ("Thumbs.db", "skip"),
            ("~$guide.docx", "skip"),
            (".DS_Store", "skip"),
        ]:
            with self.subTest(name=name):
                self.assertEqual(classify_file(name)[0], action)

    def test_scan_is_metadata_only_and_restricted_to_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / SOURCE_DIRECTORIES[SourceId.PETIN]
            (root / "nested").mkdir(parents=True)

            file = root / "nested" / "guide.docx"
            file.write_bytes(b"test document")
            before = file.stat()

            (base / "outside.txt").write_text("outside")

            report = self.make_scanner(base).scan_metadata(
                SourceId.PETIN
            )

            self.assertEqual(report.status, "completed")
            self.assertEqual(
                [item.relative_path for item in report.files],
                ["nested/guide.docx"],
            )
            self.assertEqual(report.files[0].size_bytes, 13)
            self.assertEqual(file.read_bytes(), b"test document")
            self.assertEqual(file.stat().st_mtime_ns, before.st_mtime_ns)

    def test_missing_source_and_limits(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            scanner = self.make_scanner(base)

            self.assertEqual(
                scanner.scan_metadata(SourceId.PETIN).status,
                "failed",
            )

            root = base / SOURCE_DIRECTORIES[SourceId.PETIN]
            (root / "nested" / "deeper").mkdir(parents=True)
            (root / "one.txt").touch()
            (root / "two.txt").touch()

            limited = self.make_scanner(base, max_entries=1)
            self.assertEqual(
                limited.scan_metadata(SourceId.PETIN).status,
                "partial",
            )

            shallow = self.make_scanner(base, max_depth=1)
            report = shallow.scan_metadata(SourceId.PETIN)

            self.assertIn(
                "depth_limit",
                [issue.code for issue in report.issues],
            )

    def test_directory_error_is_not_an_empty_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / SOURCE_DIRECTORIES[SourceId.PETIN]
            root.mkdir()

            scanner = self.make_scanner(base)

            with patch(
                "src.infra.source_import.os.scandir",
                side_effect=PermissionError(),
            ):
                report = scanner.scan_metadata(SourceId.PETIN)

            self.assertEqual(report.status, "failed")
            self.assertEqual(report.issues[0].code, "PermissionError")

    def test_paths_and_links(self):
        with self.assertRaises(ValidationError):
            ScanRequest(source_id="../../other")

        with self.assertRaises(ValidationError):
            SourceImportConfig(
                root="relative",
                organization_id=UUID(int=0),
            )

        self.assertTrue(
            is_link(
                SimpleNamespace(
                    st_mode=stat.S_IFDIR,
                    st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
                )
            )
        )
        self.assertTrue(is_link(SimpleNamespace(st_mode=stat.S_IFLNK)))
        self.assertFalse(is_link(SimpleNamespace(st_mode=stat.S_IFREG)))

    def test_unauthorized_account_never_calls_scanner(self):
        class NeverScan:
            async def scan(self, source_id):
                raise AssertionError(f"Scanner must not run: {source_id}")

        for is_admin, organization_id in [
            (False, UUID(int=0)),
            (True, UUID(int=1)),
        ]:
            auth = SimpleNamespace(
                is_admin=is_admin,
                user=SimpleNamespace(organization_id=organization_id),
            )

            with self.assertRaises(PermissionDeniedError):
                asyncio.run(
                    scan_source(
                        ScanRequest(source_id=SourceId.PETIN),
                        auth,
                        scanner=NeverScan(),
                        organization_id=UUID(int=0),
                    )
                )
