"""
Maakt een back-up van de website: één zip met de database en de map media.

De zip komt in BACKUP_DIR op de Pi en gaat daarna naar SharePoint, als dat ingesteld is bij
Instellingen > Integraties. Oude back-ups worden opgeruimd (zie apps/core/backup.py).

Gebruik:
    python manage.py backup_db             nu een back-up maken (ook naar SharePoint)
    python manage.py backup_db --lokaal    enkel op de Pi, niet uploaden
    python manage.py backup_db --controle  enkel de verbinding met SharePoint testen
"""

from django.core.management.base import BaseCommand, CommandError

from apps.core.backup import DAILY, MONTHLY, BackupError, run_backup, sharepoint_from_settings


class Command(BaseCommand):
    help = "Back-up van de database en de map media, naar de Pi en SharePoint."

    def add_arguments(self, parser):
        parser.add_argument("--lokaal", action="store_true", help="Niet naar SharePoint uploaden.")
        parser.add_argument("--controle", action="store_true", help="Enkel de SharePoint-koppeling testen.")

    def handle(self, *args, **options):
        if options["controle"]:
            return self.check_sharepoint()
        run = run_backup(upload=not options["lokaal"])
        if not run.ok:
            raise CommandError(f"Back-up mislukt: {run.message}")
        self.stdout.write(self.style.SUCCESS(f"Back-up gemaakt: {run.file_name} ({run.message})"))

    def check_sharepoint(self):
        try:
            sharepoint = sharepoint_from_settings()
            if sharepoint is None:
                raise CommandError("Geen SharePoint-site ingesteld bij Instellingen > Integraties.")
            sharepoint.ensure_folder(DAILY)
            sharepoint.ensure_folder(MONTHLY)
            daily, monthly = sharepoint.list(DAILY), sharepoint.list(MONTHLY)
        except BackupError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            self.style.SUCCESS(
                f"SharePoint OK: map {sharepoint.folder} bereikbaar, "
                f"{len(daily)} dagelijkse en {len(monthly)} maandelijkse back-up(s)."
            )
        )
