# Manually created
from django.db import migrations


def add_or_rename_collection_stage_decision_types(apps, schema_editor):
    decision_type = apps.get_model("leasing", "DecisionType")
    types = decision_type.objects.using(schema_editor.connection.alias)

    types.filter(
        name="Maanvuokrien maksukehotus purku-uhalla", kind__isnull=True
    ).update(kind="risk_of_rescission")
    types.filter(name="Kirjallinen maksukehotus", kind__isnull=True).update(
        name="Yksinkertainen maksukehotus", kind="simple_payment_reminder"
    )

    types.get_or_create(
        name="Maanvuokrien maksuvaatimus purku- ja oikeudenkäyntiuhalla",
        defaults={"kind": "rescission_and_litigation"},
    )
    types.get_or_create(
        name="Maanvuokrien maksuvaatimus irtisanomis- ja oikeudenkäyntiuhalla",
        defaults={"kind": "termination_and_litigation"},
    )
    types.get_or_create(
        name="Maanvuokrien maksuvaatimus oikeudenkäyntiuhalla",
        defaults={"kind": "risk_of_litigation"},
    )
    types.get_or_create(
        name="Siirto oikeuspalveluille",
        defaults={"kind": "transfer_to_legal_services"},
    )


class Migration(migrations.Migration):
    dependencies = [
        (
            "leasing",
            "0132_collectionnote_generated_decision_and_rename_demolition_stages",
        ),
    ]

    operations = [
        migrations.RunPython(
            add_or_rename_collection_stage_decision_types,
            migrations.RunPython.noop,
        ),
    ]
