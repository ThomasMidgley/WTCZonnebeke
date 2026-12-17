"""
Back-up van de website: één zip met een consistente kopie van de database en de map media.

De zip komt eerst in BACKUP_DIR op de Pi en gaat daarna via Microsoft Graph naar een
documentbibliotheek in SharePoint (Instellingen > Integraties). Daar blijven de laatste
30 dagelijkse en 12 maandelijkse back-ups staan.
"""

import logging
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import requests
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
TIMEOUT = 60
# Graph wil stukken die een veelvoud van 320 KiB zijn; 10 MiB houdt het geheugen op de Pi laag.
CHUNK_SIZE = 32 * 320 * 1024
PREFIX = "wtc-backup-"
NAME_RE = re.compile(rf"^{PREFIX}(\d{{8}})-(\d{{6}})\.zip$")
DAILY = "dagelijks"
MONTHLY = "maandelijks"
# Al gecomprimeerd: inpakken kost enkel tijd op de Pi.
STORED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf", ".zip", ".gz", ".mp4", ".avif"}


class BackupError(Exception):
    pass


def backup_name(moment=None):
    return f"{PREFIX}{(moment or datetime.now()).strftime('%Y%m%d-%H%M%S')}.zip"


def make_archive(target_dir, db_path, media_root, moment=None):
    """Maakt de zip en geeft het pad terug. De database wordt gekopieerd met de back-up-API van SQLite,
    zodat de kopie klopt, ook terwijl de site draait."""
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / backup_name(moment)
    partial = target.with_suffix(".zip.deel")
    with tempfile.TemporaryDirectory(dir=target_dir) as tmp:
        db_copy = Path(tmp) / "db.sqlite3"
        # db_path mag ook een open sqlite3-verbinding zijn (die van Django): dan geen tweede verbinding,
        # die in de tests op een vergrendelde database in het geheugen zou blijven wachten.
        own = not isinstance(db_path, sqlite3.Connection)
        source = sqlite3.connect(db_path) if own else db_path
        copy = sqlite3.connect(db_copy)
        try:
            with copy:
                source.backup(copy)
        finally:
            if own:
                source.close()
            copy.close()
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            archive.write(db_copy, "db.sqlite3")
            media_root = Path(media_root)
            if media_root.exists():
                for path in sorted(media_root.rglob("*")):
                    if path.is_file():
                        method = zipfile.ZIP_STORED if path.suffix.lower() in STORED_SUFFIXES else zipfile.ZIP_DEFLATED
                        archive.write(path, f"media/{path.relative_to(media_root).as_posix()}", compress_type=method)
    partial.rename(target)
    return target


def prune_local(backup_dir, keep_days):
    """Ruimt lokale back-ups op die ouder zijn dan keep_days (ook die van vóór december 2026)."""
    cutoff = time.time() - keep_days * 86400
    for old in Path(backup_dir).glob("*-*"):
        if old.is_file() and old.stat().st_mtime < cutoff:
            old.unlink()


def to_delete(names, keep):
    """Welke back-ups weg mogen: alles behalve de `keep` nieuwste. Andere bestanden blijven staan."""
    backups = sorted(name for name in names if NAME_RE.match(name))
    return backups[: max(len(backups) - keep, 0)]


def month_of(name):
    match = NAME_RE.match(name)
    return match.group(1)[:6] if match else None


def restore_archive(archive_path, db_path, media_root, with_media=True):
    """Zet een back-up-zip terug: de database via de back-up-API van SQLite (veilig, ook als er nog
    een verbinding open is) en, als gevraagd, de map media volledig vervangen."""
    archive_path = Path(archive_path)
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if "db.sqlite3" not in names:
            raise BackupError(f"{archive_path.name} bevat geen db.sqlite3: geen back-up van de website.")
        with tempfile.TemporaryDirectory() as tmp:
            archive.extract("db.sqlite3", tmp)
            source = sqlite3.connect(Path(tmp) / "db.sqlite3")
            target = sqlite3.connect(db_path)
            try:
                if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise BackupError("De database in de back-up is beschadigd.")
                with target:
                    source.backup(target)
            finally:
                source.close()
                target.close()
            if with_media:
                media_root = Path(media_root)
                staging = Path(tmp) / "media-nieuw"
                staging.mkdir()
                for name in names:
                    if name.startswith("media/") and not name.endswith("/"):
                        relative = Path(name[len("media/") :])
                        if relative.is_absolute() or ".." in relative.parts:
                            raise BackupError(f"Verdacht pad in de back-up: {name}")
                        destination = staging / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(name) as src, open(destination, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                media_root.mkdir(parents=True, exist_ok=True)
                for child in media_root.iterdir():
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                for child in staging.iterdir():
                    shutil.move(str(child), media_root / child.name)


class SharePoint:
    """Een map in een SharePoint-documentbibliotheek, via Graph met het recht Sites.Selected."""

    def __init__(self, site_url, library="", folder="Website-backups", token=None, session=None):
        if not site_url:
            raise BackupError("Geen SharePoint-site ingesteld (Instellingen > Integraties).")
        self.site_url = site_url.strip().rstrip("/")
        self.library = (library or "").strip()
        self.folder = (folder or "Website-backups").strip().strip("/")
        self.session = session or requests.Session()
        if token is None:
            from .mail import graph_token

            token = graph_token()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self._drive_id = None

    # --- Graph ---

    def request(self, method, url, **kwargs):
        url = url if url.startswith("https://") else f"{GRAPH}{url}"
        kwargs.setdefault("timeout", TIMEOUT)
        for _ in range(4):
            response = self.session.request(method, url, **kwargs)
            if response.status_code not in (429, 503):
                return response
            # Te veel vragen of even druk: Microsoft zegt hoe lang we moeten wachten.
            time.sleep(min(int(response.headers.get("Retry-After", 10)), 60))
        return response

    @staticmethod
    def check(response, action):
        if response.status_code < 400:
            return response
        try:
            error = response.json().get("error", {})
            detail = f"{error.get('code')}: {error.get('message')}"
        except ValueError:
            detail = response.text[:200]
        if response.status_code in (401, 403):
            detail += (
                " (heeft de app het recht Sites.Selected met admin consent, en schrijfrecht op deze site? "
                "Zie de technische referentie, hoofdstuk Back-up.)"
            )
        raise BackupError(f"{action} mislukt ({response.status_code}) {detail}")

    # --- Site, bibliotheek en map ---

    @property
    def drive_id(self):
        if self._drive_id:
            return self._drive_id
        parsed = urlparse(self.site_url)
        if not parsed.hostname or not parsed.hostname.endswith(".sharepoint.com"):
            raise BackupError(f"Geen SharePoint-adres: {self.site_url}")
        path = parsed.path.rstrip("/")
        site_ref = f"{parsed.hostname}:{quote(path)}:" if path else parsed.hostname
        site = self.check(self.request("GET", f"/sites/{site_ref}", params={"$select": "id"}), "site opzoeken").json()
        if not self.library:
            drive = self.check(self.request("GET", f"/sites/{site['id']}/drive", params={"$select": "id"}), "bibliotheek opzoeken")
            self._drive_id = drive.json()["id"]
            return self._drive_id
        drives = self.check(
            self.request("GET", f"/sites/{site['id']}/drives", params={"$select": "id,name,webUrl"}), "bibliotheken opzoeken"
        ).json()["value"]
        wanted = self.library.lower()
        for drive in drives:
            web_name = drive.get("webUrl", "").rstrip("/").rsplit("/", 1)[-1]
            if wanted in (drive.get("name", "").lower(), requests.utils.unquote(web_name).lower()):
                self._drive_id = drive["id"]
                return self._drive_id
        names = ", ".join(drive.get("name", "?") for drive in drives)
        raise BackupError(f"Bibliotheek '{self.library}' niet gevonden op de site. Wel: {names}")

    def path_url(self, relative=""):
        full = "/".join(part for part in (self.folder, relative) if part)
        return f"/drives/{self.drive_id}/root:/{quote(full)}"

    def ensure_folder(self, relative=""):
        """Maakt de map (en de bovenliggende mappen) aan als ze nog niet bestaan."""
        parts = [part for part in f"{self.folder}/{relative}".split("/") if part]
        parent = f"/drives/{self.drive_id}/root"
        done = []
        for part in parts:
            done.append(part)
            response = self.request("GET", f"/drives/{self.drive_id}/root:/{quote('/'.join(done))}", params={"$select": "id"})
            if response.status_code == 404:
                response = self.request(
                    "POST",
                    f"{parent}/children",
                    json={"name": part, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"},
                )
                if response.status_code == 409:  # Net tegelijk aangemaakt.
                    response = self.request("GET", f"/drives/{self.drive_id}/root:/{quote('/'.join(done))}")
            item = self.check(response, f"map {'/'.join(done)} aanmaken").json()
            parent = f"/drives/{self.drive_id}/items/{item['id']}"

    def list(self, relative):
        """Bestanden in een submap: lijst van dicts met id, name en size."""
        response = self.request("GET", f"{self.path_url(relative)}:/children", params={"$select": "id,name,size", "$top": 200})
        if response.status_code == 404:
            return []
        items = []
        while True:
            data = self.check(response, f"map {relative} lezen").json()
            items.extend(data.get("value", []))
            if not data.get("@odata.nextLink"):
                return items
            response = self.request("GET", data["@odata.nextLink"])

    def upload(self, local_path, relative):
        """Uploadt een bestand in stukken (upload session); werkt ook voor grote zips."""
        local_path = Path(local_path)
        size = local_path.stat().st_size
        session = self.check(
            self.request(
                "POST",
                f"{self.path_url(f'{relative}/{local_path.name}')}:/createUploadSession",
                json={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
            ),
            "upload starten",
        ).json()
        upload_url = session["uploadUrl"]
        offset = 0
        with open(local_path, "rb") as handle:
            while True:
                chunk = handle.read(CHUNK_SIZE)
                end = offset + len(chunk) - 1
                # De upload-URL is zelf de toegang: géén Authorization-header meesturen.
                for attempt in range(4):
                    try:
                        response = requests.put(
                            upload_url,
                            data=chunk,
                            headers={"Content-Length": str(len(chunk)), "Content-Range": f"bytes {offset}-{end}/{size}"},
                            timeout=TIMEOUT * 2,
                        )
                    except requests.RequestException:
                        if attempt == 3:
                            raise
                        time.sleep(5 * (attempt + 1))
                        continue
                    if response.status_code not in (429, 500, 502, 503, 504):
                        break
                    time.sleep(min(int(response.headers.get("Retry-After", 5 * (attempt + 1))), 60))
                self.check(response, "upload")
                offset = end + 1
                if response.status_code in (200, 201) or offset >= size:
                    return response.json()

    def delete(self, item_id):
        response = self.request("DELETE", f"/drives/{self.drive_id}/items/{item_id}")
        if response.status_code != 404:
            self.check(response, "oude back-up verwijderen")

    def download(self, item_id, target):
        response = self.request("GET", f"/drives/{self.drive_id}/items/{item_id}/content", stream=True)
        self.check(response, "back-up downloaden")
        with open(target, "wb") as handle:
            for block in response.iter_content(1024 * 1024):
                handle.write(block)
        return Path(target)


def upload_with_retention(sharepoint, archive_path, keep_daily, keep_monthly):
    """Uploadt naar dagelijks/, de eerste van elke maand ook naar maandelijks/, en ruimt op.
    Geeft een korte uitleg terug voor het verslag."""
    archive_path = Path(archive_path)
    notes = []
    sharepoint.ensure_folder(DAILY)
    sharepoint.upload(archive_path, DAILY)
    notes.append(f"geüpload naar {sharepoint.folder}/{DAILY}")

    sharepoint.ensure_folder(MONTHLY)
    monthly = sharepoint.list(MONTHLY)
    month = month_of(archive_path.name)
    if month and not any(month_of(item["name"]) == month for item in monthly):
        monthly.append(sharepoint.upload(archive_path, MONTHLY))
        notes.append(f"ook bewaard als maandback-up in {MONTHLY}")

    removed = 0
    for folder, items, keep in ((DAILY, sharepoint.list(DAILY), keep_daily), (MONTHLY, monthly, keep_monthly)):
        by_name = {item["name"]: item for item in items}
        for name in to_delete(by_name, keep):
            sharepoint.delete(by_name[name]["id"])
            removed += 1
    if removed:
        notes.append(f"{removed} oude back-up(s) opgeruimd")
    return "; ".join(notes)


def sharepoint_from_settings():
    from .models import Integraties

    integraties = Integraties.load()
    if not integraties.backup_site_url:
        return None
    return SharePoint(integraties.backup_site_url, integraties.backup_library, integraties.backup_folder)


def run_backup(upload=True):
    """De volledige nachtelijke back-up. Schrijft een BackupRun en mailt bij een fout."""
    from django.db import connection

    from .models import BackupRun

    run = BackupRun.objects.create()
    messages = []
    try:
        connection.ensure_connection()
        archive = make_archive(settings.BACKUP_DIR, connection.connection, settings.MEDIA_ROOT)
        run.file_name = archive.name
        run.size = archive.stat().st_size
        messages.append(f"zip gemaakt ({run.size / 1_000_000:.1f} MB)")
        prune_local(settings.BACKUP_DIR, settings.BACKUP_KEEP_DAYS)
        sharepoint = sharepoint_from_settings() if upload else None
        if sharepoint is None:
            messages.append("enkel op de Pi" + ("" if not upload else " (geen SharePoint-site ingesteld)"))
            run.ok = True
        else:
            messages.append(upload_with_retention(sharepoint, archive, settings.BACKUP_KEEP_DAILY, settings.BACKUP_KEEP_MONTHLY))
            run.ok = True
            run.uploaded = True
    except Exception as error:
        logger.exception("Back-up mislukt")
        messages.append(f"FOUT: {error}")
        run.ok = False
    run.message = "; ".join(messages)
    run.finished_at = timezone.now()
    run.save()
    if not run.ok:
        notify_failure(run)
    return run


def notify_failure(run):
    """Een mislukte back-up valt anders pas op als je ze nodig hebt."""
    from django.core.mail import send_mail

    from .models import Integraties

    if not settings.AZURE_CLIENT_SECRET:
        return
    address = Integraties.load().mail_sender
    try:
        send_mail(
            "Back-up website mislukt",
            f"De nachtelijke back-up van de website is mislukt.\n\n{run.message}\n\n"
            "Bekijk Instellingen > Back-ups in de beheeromgeving en de technische referentie, hoofdstuk Back-up.",
            None,
            [address],
            fail_silently=True,
        )
    except Exception:
        logger.exception("Kon de foutmelding over de back-up niet mailen")
