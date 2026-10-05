from django.db import migrations


def create_matching_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    schema_editor.execute(
        "CREATE INDEX IF NOT EXISTS source_record_normalized_gin "
        "ON sources_sourcerecord USING gin (normalized jsonb_path_ops)"
    )
    schema_editor.execute(
        "CREATE INDEX IF NOT EXISTS source_record_name_trgm_gin "
        "ON sources_sourcerecord USING gin (name gin_trgm_ops)"
    )


def drop_matching_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("DROP INDEX IF EXISTS source_record_name_trgm_gin")
    schema_editor.execute("DROP INDEX IF EXISTS source_record_normalized_gin")


class Migration(migrations.Migration):
    dependencies = [("sources", "0002_initial")]

    operations = [
        migrations.RunPython(create_matching_indexes, drop_matching_indexes),
    ]
