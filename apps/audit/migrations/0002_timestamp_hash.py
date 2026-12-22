from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [
        migrations.AddField(model_name="auditevent", name="hash_version", field=models.PositiveSmallIntegerField(default=1, editable=False)),
        migrations.AlterField(model_name="auditevent", name="hash_version", field=models.PositiveSmallIntegerField(default=2, editable=False)),
        migrations.AlterField(model_name="auditevent", name="created_at", field=models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
    ]
