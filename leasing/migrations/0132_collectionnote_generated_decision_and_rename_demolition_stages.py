# Manually created

import django.db.models.deletion
from django.db import migrations, models


# Fix incorrectly named collection stage enum.
# Raw SQL to bypass Django ORM validation for missing enum values.
def _rename_collection_stages(apps, schema_editor, stage_mapping):
    connection = schema_editor.connection

    with connection.cursor() as cursor:
        for old_stage, new_stage in stage_mapping:
            cursor.execute(
                "UPDATE leasing_collectionnote "
                "SET collection_stage = %s WHERE collection_stage = %s",
                [new_stage, old_stage],
            )


def rename_demolition_collection_stages(apps, schema_editor):
    _rename_collection_stages(
        apps,
        schema_editor,
        (
            ("risk_of_demolition", "risk_of_rescission"),
            (
                "risk_of_demolition_and_litigation",
                "risk_of_rescission_and_litigation",
            ),
        ),
    )


def reverse_rename_demolition_collection_stages(apps, schema_editor):
    _rename_collection_stages(
        apps,
        schema_editor,
        (
            ("risk_of_rescission", "risk_of_demolition"),
            (
                "risk_of_rescission_and_litigation",
                "risk_of_demolition_and_litigation",
            ),
        ),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("leasing", "0131_leasearea_state"),
    ]

    operations = [
        migrations.AddField(
            model_name="collectionnote",
            name="generated_decision",
            field=models.OneToOneField(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="source_collection_note",
                to="leasing.decision",
                verbose_name="Generated decision",
            ),
        ),
        migrations.RunPython(
            rename_demolition_collection_stages,
            reverse_rename_demolition_collection_stages,
        ),
    ]
