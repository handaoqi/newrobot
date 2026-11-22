from django.core.management.base import BaseCommand

from monitoring.services.ssh_activity_service import prune_activity


class Command(BaseCommand):
    help = "Remove SSH commands and ended sessions older than seven days."

    def handle(self, *args, **options):
        self.stdout.write(str(prune_activity()))
