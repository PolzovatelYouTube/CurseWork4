from django.core.management import BaseCommand, call_command
from apps.sources.storage_guard import exclusive_operation


class Command(BaseCommand):
    help = "Подготавливает окружение под общим барьером резервирования"

    def add_arguments(self, parser):
        parser.add_argument("--database-only", action="store_true")

    def handle(self, *args, **options):
        with exclusive_operation():
            call_command("migrate", interactive=False)
            if not options["database_only"]:
                call_command("collectstatic", interactive=False)
            call_command("seed_roles")
