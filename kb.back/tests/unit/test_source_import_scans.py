import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from ddf.application.exceptions import NotFoundError

from src.application.auth.exceptions import PermissionDeniedError
from src.application.source_import import ScanReport, ScanRequest, SourceId
from src.application.source_import_scans import create_scan, get_scan


class SavedScanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.org = UUID(int=0)
        self.auth = SimpleNamespace(
            is_admin=True,
            user=SimpleNamespace(id=uuid4(), organization_id=self.org),
        )
        self.scanner = SimpleNamespace(
            scan=AsyncMock(return_value=ScanReport(source_id=SourceId.PETIN)),
        )
        self.repository = SimpleNamespace(
            create=AsyncMock(), read=AsyncMock(return_value=None),
        )
        self.uow = SimpleNamespace(commit=AsyncMock())

    async def create(self):
        return await create_scan(
            ScanRequest(source_id=SourceId.PETIN), self.auth,
            scanner=self.scanner, organization_id=self.org,
            repository=self.repository, uow=self.uow,
        )

    async def test_create_saves_and_commits(self):
        saved = await self.create()
        self.assertEqual(saved.created_by, self.auth.user.id)
        self.assertEqual(saved.source_id, SourceId.PETIN)
        self.repository.create.assert_awaited_once_with(saved, organization_id=self.org)
        self.uow.commit.assert_awaited_once()

    async def test_get_uses_saved_report_without_rescanning(self):
        saved = await self.create()
        self.scanner.scan.reset_mock()
        self.repository.read.return_value = saved
        loaded = await get_scan(
            saved.scan_id, self.auth, organization_id=self.org, repository=self.repository,
        )
        self.assertEqual(loaded, saved)
        self.repository.read.assert_awaited_once_with(saved.scan_id, organization_id=self.org)
        self.scanner.scan.assert_not_awaited()

    async def test_missing_scan_returns_not_found(self):
        with self.assertRaises(NotFoundError):
            await get_scan(
                uuid4(), self.auth, organization_id=self.org, repository=self.repository,
            )

    async def test_access_denied_before_scan_or_read(self):
        for is_admin, org in ((False, self.org), (True, UUID(int=1))):
            self.auth.is_admin = is_admin
            self.auth.user.organization_id = org
            with self.assertRaises(PermissionDeniedError):
                await self.create()
            with self.assertRaises(PermissionDeniedError):
                await get_scan(
                    uuid4(), self.auth, organization_id=self.org, repository=self.repository,
                )
        self.scanner.scan.assert_not_awaited()
        self.repository.create.assert_not_awaited()
        self.repository.read.assert_not_awaited()
        self.uow.commit.assert_not_awaited()

    async def test_failed_scan_is_preserved(self):
        self.scanner.scan.return_value = ScanReport(source_id=SourceId.PETIN, status="failed")
        saved = await self.create()
        self.assertEqual(saved.status, "failed")
        self.uow.commit.assert_awaited_once()

    async def test_save_failure_does_not_commit(self):
        self.repository.create.side_effect = RuntimeError("Database unavailable")
        with self.assertRaises(RuntimeError):
            await self.create()
        self.uow.commit.assert_not_awaited()
