from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import apps.quality.models


class Migration(migrations.Migration):
    dependencies = [("quality", "0002_initial"), ("sources", "0004_classification"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="MetricConfiguration", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
            ("name", models.CharField(max_length=120)),
            ("weights", models.JSONField(default=apps.quality.models.default_weights)),
            ("quality_weights", models.JSONField(default=apps.quality.models.default_quality_weights)),
            ("volume_budget_bytes", models.PositiveBigIntegerField(default=1000000000)),
            ("stale_days", models.PositiveIntegerField(default=365)), ("unused_days", models.PositiveIntegerField(default=365)),
            ("price_per_gb", models.FloatField(blank=True, null=True)), ("energy_per_gb", models.FloatField(blank=True, null=True)),
            ("coefficient_source", models.CharField(blank=True, max_length=500)),
            ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ], options={"abstract": False}),
        migrations.CreateModel(name="FileAsset", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
            ("file", models.FileField(upload_to="inventory/%Y/%m/")), ("name", models.CharField(max_length=255)),
            ("role", models.CharField(max_length=16, choices=[("backup", "Резервная копия"), ("derived", "Производная копия")])),
            ("size_bytes", models.PositiveBigIntegerField()), ("checksum_sha256", models.CharField(max_length=64)),
            ("source_created_at", models.DateTimeField(blank=True, null=True)), ("last_accessed_at", models.DateTimeField(blank=True, null=True)),
            ("source_modified_at", models.DateTimeField(blank=True, null=True)), ("last_verified_at", models.DateTimeField(blank=True, null=True)),
            ("retention_days", models.PositiveIntegerField(blank=True, null=True)),
            ("batch", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="file_assets", to="sources.importbatch")),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ], options={"abstract": False}),
        migrations.AlterField("ecologysnapshot", "ecology_index", models.FloatField(default=None, null=True)),
        migrations.AddField("ecologysnapshot", "owner", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        migrations.AddField("ecologysnapshot", "configuration", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="quality.metricconfiguration")),
        migrations.AddField("ecologysnapshot", "configuration_values", models.JSONField(default=dict)),
        migrations.AddField("ecologysnapshot", "metrics", models.JSONField(default=dict)),
        migrations.AddField("ecologysnapshot", "methodology_version", models.CharField(default="legacy", max_length=32)),
    ] + [migrations.AlterField("ecologysnapshot", name, models.FloatField(default=None, null=True))
         for name in ("duplicate_ratio", "stale_ratio", "incomplete_ratio", "invalid_ratio", "conflict_ratio",
                      "volume_score", "redundancy_score", "relevance_score", "quality_score")]
