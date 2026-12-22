"""Live promotion demo using synthetic records in its own disposable DB."""
import hashlib,os
from pathlib import Path
import sys
sys.path.insert(0,"/app");os.environ["DJANGO_SETTINGS_MODULE"]="config.settings"
import django
django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from apps.sources.models import DataSource,ImportBatch
from apps.sources.services import process_batch
from apps.quality.models import MetricConfiguration
from apps.quality.services import calculate_snapshot
assert settings.DATABASES["default"]["NAME"]=="review2_ui"
settings.MEDIA_ROOT=Path("/test-run/media");settings.BACKUP_ROOT=Path("/test-run/backups")
call_command("migrate",interactive=False,verbosity=0)
user=get_user_model().objects.create_user("review2-demo",password=os.environ["REVISION_UI_PASSWORD"])
user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
data=("source_id,name,inn,kpp,address,email,source_updated_at\n"
      "PROMOTE-1,Контрольный поставщик промоции,7707083893,770701001,Контрольный адрес 1,promotion@example.invalid,2026-10-01T00:00:00Z\n"
      "REFUSE-1,Некорректный контрольный реквизит,0000000000,,Контрольный адрес 2,,2026-10-01T00:00:00Z\n").encode("utf-8")
source=DataSource.objects.create(name="Контроль одиночных записей",code="review2-ui",kind="csv",owner=user)
batch=ImportBatch.objects.create(source=source,uploaded_by=user,original_name="promotion-control.csv",file=SimpleUploadedFile("promotion-control.csv",data),size_bytes=len(data),checksum_sha256=hashlib.sha256(data).hexdigest())
process_batch(batch.pk)
config=MetricConfiguration.objects.create(name="Контроль промоции",volume_budget_bytes=104857600,created_by=user,
   price_per_gb=10,energy_per_gb=.1,coefficient_source="Условные коэффициенты контрольного примера")
calculate_snapshot(configuration=config)
call_command("runserver","0.0.0.0:8000",use_reloader=False)
