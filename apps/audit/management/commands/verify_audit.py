from django.core.management.base import BaseCommand, CommandError
from apps.audit.services import verify_chain
class Command(BaseCommand):
    help = "Проверяет хеш-цепочку журнала аудита"
    def handle(self, *args, **options):
        valid, event_id = verify_chain()
        if not valid: raise CommandError(f"Нарушение цепочки у события {event_id}")
        self.stdout.write(self.style.SUCCESS("Цепочка аудита целостна"))
