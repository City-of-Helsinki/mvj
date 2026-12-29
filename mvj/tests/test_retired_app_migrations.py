import uuid

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings
from django.utils import timezone


@pytest.mark.django_db(transaction=True)
@override_settings(
    MIGRATION_MODULES={
        "forms": "forms.migrations",
        "plotsearch": "plotsearch.migrations",
    }
)
def test_retirement_migrations_drop_only_application_tables():
    loader = MigrationLoader(connection)
    state = loader.project_state(
        [
            ("forms", "0028_add_hidden_field_type"),
            ("plotsearch", "0045_areasearchstatus_translations"),
            ("leasing", "0134_merge_collection_stage_decision_types"),
            ("batchrun", "0014_alter_job_created_at_alter_job_modified_at_and_more"),
            ("file_operations", "0001_initial"),
        ]
    )
    command_model = state.apps.get_model("batchrun", "Command")
    job_model = state.apps.get_model("batchrun", "Job")
    schedule_model = state.apps.get_model("batchrun", "ScheduledJob")
    queue_model = state.apps.get_model("batchrun", "JobRunQueueItem")
    retention, _created = state.apps.get_model(
        "batchrun", "JobHistoryRetentionPolicy"
    ).objects.get_or_create(identifier="default")
    command = command_model.objects.create(
        name="update_plotsearch_stage", type="django-manage"
    )
    job = job_model.objects.create(command=command, history_retention_policy=retention)
    job_timezone, _created = state.apps.get_model(
        "batchrun", "Timezone"
    ).objects.get_or_create(name="UTC")
    schedule = schedule_model.objects.create(
        job=job,
        timezone=job_timezone,
        enabled=True,
        **{
            field: "*"
            for field in (
                "years",
                "months",
                "days_of_month",
                "weekdays",
                "hours",
                "minutes",
            )
        },
    )
    queue_model.objects.create(scheduled_job=schedule, run_at=timezone.now())
    content_type, _created = state.apps.get_model(
        "contenttypes", "ContentType"
    ).objects.get_or_create(app_label="forms", model="attachment")
    scan_model = state.apps.get_model("file_operations", "FileScanStatus")
    scan = scan_model.objects.create(
        content_type=content_type,
        object_id=1,
        filepath="retired.pdf",
        filefield_name="attachment",
    )
    schema = f"retirement_test_{uuid.uuid4().hex}"
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute("SHOW search_path")
        original_search_path = cursor.fetchone()[0]
        cursor.execute(f"CREATE SCHEMA {quote(schema)}")
        cursor.execute(f"SET search_path TO {quote(schema)}, public")

    try:
        with connection.schema_editor() as editor:
            for app_label in ("forms", "plotsearch"):
                for model in state.apps.get_app_config(app_label).get_models():
                    editor.create_model(model)
        with connection.cursor() as cursor:
            cursor.execute("CREATE VIEW entry_view AS SELECT id FROM forms_entry")
            cursor.execute("SELECT COUNT(*) FROM public.leasing_lease")
            lease_count = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM public.leasing_relatedlease")
            edge_count = cursor.fetchone()[0]

        for node in (
            ("plotsearch", "0046_remove_areasearch_answer_and_more"),
            ("forms", "0029_remove_answeropeningrecord_answer_and_more"),
        ):
            with connection.schema_editor() as editor:
                state = loader.get_migration(*node).apply(state, editor)

        assert not any(
            app_label in ("forms", "plotsearch")
            for app_label, _model_name in state.models
        )
        schedule.refresh_from_db()
        job.refresh_from_db()
        command.refresh_from_db()
        assert not schedule.enabled
        assert job.deleted is not None
        assert command.deleted is not None
        assert not queue_model.objects.filter(scheduled_job=schedule).exists()
        assert not scan_model.objects.filter(pk=scan.pk).exists()
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = %s", [schema]
            )
            assert cursor.fetchall() == []
            cursor.execute("SELECT COUNT(*) FROM public.leasing_lease")
            assert cursor.fetchone()[0] == lease_count
            cursor.execute("SELECT COUNT(*) FROM public.leasing_relatedlease")
            assert cursor.fetchone()[0] == edge_count
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('search_path', %s, false)", [original_search_path]
            )
            cursor.execute(f"DROP SCHEMA {quote(schema)} CASCADE")
