import sqlite3
import tempfile
import zipfile
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings

from apps.core import backup
from apps.core.models import BackupRun, Integraties


def make_db(path, value):
    connection = sqlite3.connect(path)
    with connection:
        connection.execute("CREATE TABLE t (v TEXT)")
        connection.execute("INSERT INTO t VALUES (?)", (value,))
    connection.close()


def read_db(path):
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT v FROM t").fetchone()[0]
    finally:
        connection.close()


class ArchiveTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "db.sqlite3"
        make_db(self.db, "origineel")
        self.media = self.tmp / "media"
        (self.media / "original_images").mkdir(parents=True)
        (self.media / "original_images" / "foto.jpg").write_bytes(b"jpg")
        (self.media / "documents").mkdir()
        (self.media / "documents" / "reglement.txt").write_text("tekst")

    def test_archive_holds_database_and_media(self):
        archive = backup.make_archive(self.tmp / "backups", self.db, self.media, moment=datetime(2026, 12, 16, 2, 30))
        self.assertEqual(archive.name, "wtc-backup-20261216-023000.zip")
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(
                sorted(zf.namelist()), ["db.sqlite3", "media/documents/reglement.txt", "media/original_images/foto.jpg"]
            )
            self.assertEqual(zf.getinfo("media/original_images/foto.jpg").compress_type, zipfile.ZIP_STORED)
        self.assertEqual(list((self.tmp / "backups").glob("*.deel")), [])

    def test_restore_puts_database_and_media_back(self):
        archive = backup.make_archive(self.tmp / "backups", self.db, self.media)
        make_db_path = self.tmp / "live.sqlite3"
        make_db(make_db_path, "nieuwer")
        live_media = self.tmp / "live-media"
        live_media.mkdir()
        (live_media / "weg.txt").write_text("x")

        backup.restore_archive(archive, make_db_path, live_media)

        self.assertEqual(read_db(make_db_path), "origineel")
        self.assertFalse((live_media / "weg.txt").exists())
        self.assertEqual((live_media / "original_images" / "foto.jpg").read_bytes(), b"jpg")

    def test_restore_without_media_keeps_media(self):
        archive = backup.make_archive(self.tmp / "backups", self.db, self.media)
        live_media = self.tmp / "live-media"
        live_media.mkdir()
        (live_media / "blijft.txt").write_text("x")
        backup.restore_archive(archive, self.tmp / "live.sqlite3", live_media, with_media=False)
        self.assertTrue((live_media / "blijft.txt").exists())

    def test_restore_refuses_foreign_zip(self):
        other = self.tmp / "ander.zip"
        with zipfile.ZipFile(other, "w") as zf:
            zf.writestr("iets.txt", "x")
        with self.assertRaises(backup.BackupError):
            backup.restore_archive(other, self.tmp / "live.sqlite3", self.tmp / "m")

    def test_restore_refuses_path_outside_media(self):
        evil = self.tmp / "kwaad.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.write(self.db, "db.sqlite3")
            zf.writestr("media/../../buiten.txt", "x")
        with self.assertRaises(backup.BackupError):
            backup.restore_archive(evil, self.tmp / "live.sqlite3", self.tmp / "m")
        self.assertFalse((self.tmp / "buiten.txt").exists())


class RetentionTests(TestCase):
    def test_keeps_newest_and_ignores_other_files(self):
        names = [f"wtc-backup-202612{day:02d}-023000.zip" for day in range(1, 11)] + ["notities.docx"]
        removed = backup.to_delete(names, keep=7)
        self.assertEqual(removed, [f"wtc-backup-202612{day:02d}-023000.zip" for day in (1, 2, 3)])

    def test_nothing_to_delete_when_few(self):
        self.assertEqual(backup.to_delete(["wtc-backup-20261201-023000.zip"], keep=30), [])


class FakeResponse:
    def __init__(self, status, data=None):
        self.status_code = status
        self._data = data or {}
        self.headers = {}
        self.text = ""

    def json(self):
        return self._data


class FakeDrive:
    """Bootst de paar Graph-aanroepen na die de back-up gebruikt."""

    def __init__(self, daily=(), monthly=()):
        self.folders = {"dagelijks": list(daily), "maandelijks": list(monthly)}
        self.existing_dirs = set()
        self.deleted = []
        self.headers = {}
        self.uploads = []

    def request(self, method, url, **kwargs):
        if url.endswith("/sites/club.sharepoint.com:/sites/Bestuur:"):
            return FakeResponse(200, {"id": "site1"})
        if url.endswith("/sites/site1/drive"):
            return FakeResponse(200, {"id": "drive1"})
        if method == "GET" and url.endswith(":/children"):
            folder = url.rsplit(":/children", 1)[0].rsplit("/", 1)[-1]
            return FakeResponse(200, {"value": [{"id": n, "name": n, "size": 1} for n in self.folders[folder]]})
        if method == "GET" and "/root:/" in url:
            path = url.split("/root:/")[1]
            return FakeResponse(200, {"id": path}) if path in self.existing_dirs else FakeResponse(404)
        if method == "POST" and url.endswith("/children"):
            parent = url.split("/items/")[1].rsplit("/children", 1)[0] if "/items/" in url else ""
            path = f"{parent}/{kwargs['json']['name']}".strip("/")
            self.existing_dirs.add(path)
            return FakeResponse(201, {"id": path})
        if method == "POST" and url.endswith(":/createUploadSession"):
            target = url.split("/root:/")[1].rsplit(":", 1)[0]
            return FakeResponse(200, {"uploadUrl": f"https://upload/{target}"})
        if method == "DELETE":
            item = url.rsplit("/", 1)[1]
            self.deleted.append(item)
            return FakeResponse(204)
        raise AssertionError(f"Onverwachte aanroep {method} {url}")

    def put(self, url, data, headers, timeout):
        target = url.replace("https://upload/", "")
        folder, name = target.split("/")[-2:]
        self.folders[folder].append(name)
        self.uploads.append(target)
        return FakeResponse(201, {"id": name, "name": name})


class SharePointTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.archive = self.tmp / "wtc-backup-20261216-023000.zip"
        self.archive.write_bytes(b"zipdata")

    def sharepoint(self, drive):
        sp = backup.SharePoint("https://club.sharepoint.com/sites/Bestuur/", token="t", session=drive)
        sp.request = drive.request
        return sp

    def test_first_backup_of_month_also_goes_to_monthly(self):
        drive = FakeDrive(monthly=["wtc-backup-20261101-023000.zip"])
        with mock.patch.object(backup.requests, "put", drive.put):
            notes = backup.upload_with_retention(self.sharepoint(drive), self.archive, keep_daily=30, keep_monthly=12)
        self.assertEqual(
            drive.uploads,
            ["Website-backups/dagelijks/wtc-backup-20261216-023000.zip", "Website-backups/maandelijks/wtc-backup-20261216-023000.zip"],
        )
        self.assertIn("maandback-up", notes)
        self.assertIn("Website-backups/dagelijks", drive.existing_dirs)

    def test_second_backup_of_month_only_daily_and_prunes(self):
        daily = [f"wtc-backup-202612{day:02d}-023000.zip" for day in range(1, 16)]
        monthly = [f"wtc-backup-2026{month:02d}01-023000.zip" for month in range(1, 13)]
        drive = FakeDrive(daily=daily, monthly=monthly)
        with mock.patch.object(backup.requests, "put", drive.put):
            backup.upload_with_retention(self.sharepoint(drive), self.archive, keep_daily=10, keep_monthly=12)
        self.assertEqual(drive.uploads, ["Website-backups/dagelijks/wtc-backup-20261216-023000.zip"])
        # 16 dagelijkse, 10 blijven: de 6 oudste weg. Maandelijks: 12, dus niets.
        self.assertEqual(drive.deleted, daily[:6])

    def test_named_library_not_found_lists_others(self):
        drive = FakeDrive()
        original = drive.request

        def request(method, url, **kwargs):
            if url.endswith("/sites/site1/drives"):
                return FakeResponse(200, {"value": [{"id": "d", "name": "Documenten", "webUrl": "https://x/Gedeelde documenten"}]})
            return original(method, url, **kwargs)

        sp = backup.SharePoint("https://club.sharepoint.com/sites/Bestuur", library="Archief", token="t", session=drive)
        sp.request = request
        with self.assertRaisesMessage(backup.BackupError, "Documenten"):
            sp.drive_id
        sp._drive_id = None
        sp.library = "Gedeelde documenten"
        self.assertEqual(sp.drive_id, "d")

    def test_forbidden_explains_permission(self):
        with self.assertRaisesMessage(backup.BackupError, "Sites.Selected"):
            backup.SharePoint.check(FakeResponse(403, {"error": {"code": "accessDenied", "message": "nee"}}), "site opzoeken")

    def test_rejects_non_sharepoint_url(self):
        sp = backup.SharePoint("https://example.com/sites/x", token="t", session=FakeDrive())
        with self.assertRaises(backup.BackupError):
            sp.drive_id


class RunBackupTests(TransactionTestCase):
    # Geen open transactie rond de test: de back-up leest de database zoals in productie.

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.override = override_settings(BACKUP_DIR=self.tmp / "backups", MEDIA_ROOT=self.tmp / "media")
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_without_site_only_local(self):
        run = backup.run_backup()
        self.assertTrue(run.ok)
        self.assertFalse(run.uploaded)
        self.assertIn("enkel op de Pi", run.message)
        self.assertTrue((self.tmp / "backups" / run.file_name).exists())

    def test_upload_failure_is_recorded_and_mailed(self):
        integraties = Integraties.load()
        integraties.backup_site_url = "https://club.sharepoint.com/sites/Bestuur"
        integraties.save()
        with (
            mock.patch.object(backup, "sharepoint_from_settings", side_effect=backup.BackupError("geen toegang")),
            mock.patch.object(backup, "notify_failure") as notify,
        ):
            run = backup.run_backup()
        self.assertFalse(run.ok)
        self.assertIn("geen toegang", run.message)
        notify.assert_called_once()
        # De zip op de Pi is er wel.
        self.assertTrue((self.tmp / "backups" / run.file_name).exists())

    def test_command_lokaal(self):
        out = StringIO()
        call_command("backup_db", "--lokaal", stdout=out)
        self.assertIn("Back-up gemaakt", out.getvalue())
        self.assertEqual(BackupRun.objects.count(), 1)


class BackupAdminTests(TestCase):
    def test_superuser_sees_backup_list(self):
        BackupRun.objects.create(ok=True, file_name="wtc-backup-20261216-023000.zip", message="zip gemaakt")
        user = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.client.force_login(user)
        response = self.client.get("/admin/backups/")
        self.assertContains(response, "zip gemaakt")
