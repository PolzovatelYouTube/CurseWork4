from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sources", "0003_inventory_dates")]
    operations = [
        migrations.AddField("datasource", "category", models.CharField(max_length=120, blank=True)),
        migrations.AddField("datasource", "department", models.CharField(max_length=120, blank=True)),
    ]
