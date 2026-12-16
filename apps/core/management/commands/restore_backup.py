"""
Zet een back-up terug: de database en (standaard) de map media.

Gebruik:
    python manage.py restore_backup --lijst                       back-ups in SharePoint en op de Pi tonen
    python manage.py restore_backup wtc-backup-20261216-023000.zip  die back-up terugzetten
    python manage.py restore_backup <naam> --zonder-media         enkel de database

Een naam die niet op de Pi staat (in BACKUP_DIR), wordt uit SharePoint gehaald.
Vóór het terugzetten maakt het commando eerst nog een back-up van de huidige toestand (enkel op de Pi).
Herstart daarna de container in Portainer.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.core.backup import DAILY, MONTHLY, NAME_RE, BackupError, restore_archive, run_backup, sharepoint_from_settings


class Command(BaseCommand):
    help = "Back-up terugzetten (database en media), van de Pi of uit SharePoint."

    def add_arguments(self, parser):
        parser.add_argument("naam", nargs="?", help="Bestandsnaam van de back-up (wtc-backup-...zip) of een pad.")
        parser.add_argument("--lijst", action="store_true", help="Beschikbare back-ups tonen.")
        parser.add_argument("--zonder-media", action="store_true", help="Enkel de database terugzetten.")
        parser.add_argument("--ja", action="store_true", help="Niet om bevestiging vragen.")

    def handle(self, *args, **options):
        try:
            if options["lijst"] or not options["naam"]:
                return self.show_list()
            self.restore(options["naam"], with_media=not options["zonder_media"], confirmed=options["ja"])
        except BackupError as error:
            raise CommandError(str(error)) from error

    def show_list(self):
        local = sorted(path.name for path in settings.BACKUP_DIR.glob("wtc-backup-*.zip"))
        self.stdout.write("Op de Pi:")
        for name in local or ["(geen)"]:
            self.stdout.write(f"  {name}")
        sharepoint = sharepoint_from_settings()
        if sharepoint:
            for folder in (DAILY, MONTHLY):
                names = sorted(item["name"] for item in sharepoint.list(folder) if NAME_RE.match(item["name"]))
                self.stdout.write(f"In SharePoint ({sharepoint.folder}/{folder}):")
                for name in names or ["(geen)"]:
                    self.stdout.write(f"  {name}")

    def find(self, name):
        path = Path(name)
        if path.is_file():
            return path
        local = settings.BACKUP_DIR / path.name
        if local.is_file():
            return local
        sharepoint = sharepoint_from_settings()
        if sharepoint is None:
            raise BackupError(f"{name} staat niet op de Pi en er is geen SharePoint-site ingesteld.")
        for folder in (DAILY, MONTHLY):
            for item in sharepoint.list(folder):
                if item["name"] == path.name:
                    self.stdout.write(f"Downloaden uit SharePoint: {folder}/{path.name}")
                    settings.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                    return sharepoint.download(item["id"], local)
        raise BackupError(f"Back-up {path.name} niet gevonden, ook niet in SharePoint. Bekijk --lijst.")

    def restore(self, name, with_media, confirmed):
        archive = self.find(name)
        what = "de database en de map media" if with_media else "enkel de database"
        if not confirmed:
            answer = input(f"{archive.name} terugzetten ({what})? Alles van daarna gaat verloren. Typ ja: ")
            if answer.strip().lower() != "ja":
                raise CommandError("Afgebroken, er is niets gewijzigd.")
        safety = run_backup(upload=False)
        if not safety.ok:
            raise CommandError(f"Kon eerst geen veiligheidsback-up maken: {safety.message}")
        self.stdout.write(f"Huidige toestand bewaard als {safety.file_name}")
        connection.close()
        restore_archive(archive, settings.DATABASES["default"]["NAME"], settings.MEDIA_ROOT, with_media=with_media)
        self.stdout.write(
            self.style.SUCCESS(f"{archive.name} teruggezet ({what}). Herstart nu de container in Portainer.")
        )
