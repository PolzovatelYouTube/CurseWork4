from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("suppliers", "0001_initial")]
    operations = [
        migrations.AddField(model_name="goldensupplier", name="merged_into", field=models.ForeignKey(null=True, blank=True, on_delete=django.db.models.deletion.PROTECT, related_name="merged_predecessors", to="suppliers.goldensupplier")),
        migrations.AlterField(model_name="goldensupplier", name="inn", field=models.CharField(max_length=12, db_index=True)),
        migrations.AddConstraint(model_name="goldensupplier", constraint=models.UniqueConstraint(fields=["inn"], condition=models.Q(merged_into__isnull=True), name="unique_live_supplier_inn")),
    ]
