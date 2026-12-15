# Manually created
from django.db import migrations


def merge_risk_of_litigation_decision_types(apps, schema_editor):
    decision_type = apps.get_model("leasing", "DecisionType")
    decision = apps.get_model("leasing", "Decision")

    existing_type = decision_type.objects.filter(
        name="Maanvuokrien maksukeh. oikeudenkäyntiuh."
    ).first()
    duplicate_type = decision_type.objects.filter(
        name="Maanvuokrien maksuvaatimus oikeudenkäyntiuhalla"
    ).first()

    if not existing_type or not duplicate_type:
        return

    decision.objects.filter(type_id=duplicate_type.pk).update(type_id=existing_type.pk)
    existing_type.name = duplicate_type.name
    existing_type.kind = duplicate_type.kind
    existing_type.save()
    duplicate_type.delete()


def rename_risk_of_recission_decision_type(apps, schema_editor):
    decision_type = apps.get_model("leasing", "DecisionType")
    risk_of_recission_type = decision_type.objects.filter(
        name="Maanvuokrien maksukehotus purku-uhalla"
    ).first()

    if risk_of_recission_type:
        risk_of_recission_type.name = "Maanvuokrien maksuvaatimus purku-uhalla"
        risk_of_recission_type.save()


class Migration(migrations.Migration):
    dependencies = [
        ("leasing", "0133_add_collection_stage_decision_types"),
    ]

    operations = [
        migrations.RunPython(
            merge_risk_of_litigation_decision_types,
            migrations.RunPython.noop,
        ),
        migrations.RunPython(
            rename_risk_of_recission_decision_type,
            migrations.RunPython.noop,
        ),
    ]
