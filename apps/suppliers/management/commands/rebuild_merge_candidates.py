from django.core.management.base import BaseCommand, CommandError

from apps.sources.models import ImportBatch
from apps.suppliers.services import find_merge_candidates


class Command(BaseCommand):
    help = "Перестроить кандидатов на слияние для одного или всех завершённых импортов."

    def add_arguments(self, parser):
        parser.add_argument("--batch-id", type=int)
        parser.add_argument("--all", action="store_true", dest="all_batches")

    def handle(self, *args, **options):
        batch_id = options["batch_id"]
        all_batches = options["all_batches"]
        if bool(batch_id) == bool(all_batches):
            raise CommandError("Укажите ровно один параметр: --batch-id ID или --all.")

        batches = ImportBatch.objects.filter(status=ImportBatch.Status.COMPLETED).order_by("pk")
        if batch_id:
            batches = batches.filter(pk=batch_id)
            if not batches.exists():
                raise CommandError("Завершённый импорт с таким ID не найден.")

        total = 0
        for batch in batches.iterator():
            count = find_merge_candidates(batch.pk)
            total += count
            self.stdout.write(f"Импорт {batch.pk}: найдено пар — {count}")
        self.stdout.write(self.style.SUCCESS(f"Обработка завершена. Всего найдено пар: {total}"))
