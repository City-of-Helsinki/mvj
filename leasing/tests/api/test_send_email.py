import json
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from unittest.mock import patch

import pytest
import requests
from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.serializers.json import DjangoJSONEncoder
from django.urls import reverse
from django.utils import timezone
from django_q.models import OrmQ
from django_q.signing import SignedPackage
from rest_framework import status

from file_operations.errors import FileUnsafeError
from leasing.enums import EmailLogType, PollutedLandRentConditionState
from leasing.models import EmailLog
from leasing.viewsets.email import (
    _scan_attachments,
    get_constructability_email_context,
    process_email_request,
    send_constructability_reminder_email,
)
from users.models import User
from utils.email import EmailMessageInput


@pytest.mark.django_db
def test_constructability_email_content(
    lease_factory, lease_area_factory, lease_area_address_factory
):
    lease = lease_factory()
    first_area = lease_area_factory(lease=lease, identifier="12345")
    lease_area_address_factory(lease_area=first_area, address="Address 1")
    lease_area_address_factory(lease_area=first_area, address="Address 2")
    lease_area_address_factory(
        lease_area=first_area, address="", postal_code="00000", city="Helsinki"
    )

    second_area = lease_area_factory(lease=lease, identifier="67890")
    lease_area_address_factory(
        lease_area=second_area,
        address="Address 3",
        postal_code="00000",
        city="Helsinki",
    )

    user = User(first_name="User", last_name="Tester")

    comment = "test comment"
    context = get_constructability_email_context(lease, user, comment)

    assert context == {
        "lease_identifier": str(lease.identifier),
        "lease_areas": [
            {"identifier": "12345", "addresses": "Address 1 - Address 2"},
            {
                "identifier": "67890",
                "addresses": "Address 3, 00000 Helsinki",
            },
        ],
        "comment": comment,
        "sender_name": "User Tester",
    }


@pytest.mark.django_db
def test_send_email(django_db_setup, client, lease_test_data, user_factory):
    """Email sending works via the send-email API, and details are saved to email log."""
    user = user_factory(username="test_user", email="test_user@example.com")
    user.set_password("test_password")
    user.save()

    user2 = user_factory(username="test_user2", email="test_user2@example.com")
    user3 = user_factory(
        username="test_user3"
    )  # Users without email should not receive emails

    permission_names = ["view_lease"]
    for permission_name in permission_names:
        user.user_permissions.add(
            Permission.objects.get(
                codename=permission_name, content_type__app_label="leasing"
            )
        )

    lease = lease_test_data["lease"]
    email_body = "Test email text"

    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [user2.id, user3.id],
        "text": email_body,
    }

    client.login(username="test_user", password="test_password")
    url = reverse("v1:send-email")

    with (
        patch("leasing.viewsets.email.async_task") as mock_task,
        patch("leasing.viewsets.email.send_email") as mock_send_email,
        patch("leasing.viewsets.email.schedule"),
    ):
        response = client.post(
            url,
            data=json.dumps(data, cls=DjangoJSONEncoder),
            content_type="application/json",
        )

        mock_send_email.assert_not_called()
        assert response.status_code == 200, "%s %s" % (
            response.status_code,
            response.data,
        )
        assert response.data == {"started": True}
        task, *args = mock_task.call_args.args
        assert task is process_email_request
        task(*args)
        mock_send_email.assert_called_once()

    sent_email = mock_send_email.call_args.args[0]
    assert sent_email["from_email"] == settings.DEFAULT_NO_REPLY_FROM_EMAIL
    assert mock_send_email.call_args.kwargs["body_is_html"] is True
    assert sent_email["cc"] == [user.email]

    # Details are logged to EmailLog
    email_log = EmailLog.objects.get(object_id=lease.id, user_id=user.id)
    assert email_log.content_object == lease
    assert email_log.type == EmailLogType.CONSTRUCTABILITY
    assert email_log.user == user
    assert email_log.text == sent_email["body"]

    # Email was only sent to users with an email address (user2)
    assert email_log.recipients.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "scan_enabled,scan_result,scheduled",
    [
        (False, "timeout", False),
        (True, "clean", False),
        (True, "clean", True),
        (True, "infected", False),
        (True, "infected", True),
        (True, "timeout", True),
        (True, "invalid", False),
    ],
)
def test_send_email_with_attachments(
    client,
    lease_factory,
    user_factory,
    settings,
    scan_enabled,
    scan_result,
    scheduled,
):
    settings.FLAG_FILE_SCAN = scan_enabled
    user = user_factory(email="sender@example.com")
    user.user_permissions.add(
        Permission.objects.get(codename="view_lease", content_type__app_label="leasing")
    )
    recipient = user_factory(email="recipient@example.com")
    lease = lease_factory()
    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [recipient.id],
        "text": "Test email text",
    }
    if scheduled:
        data["scheduled_date"] = (timezone.now() + timedelta(days=1)).isoformat()
    uploaded_file = SimpleUploadedFile(
        "supporting-document.txt", b"file contents", content_type="text/plain"
    )
    client.force_login(user)

    with (
        patch("leasing.viewsets.email.send_email") as mock_send_email,
        patch("leasing.viewsets.email.schedule") as mock_schedule,
        patch("leasing.viewsets.email.async_task") as mock_task,
        patch("requests.post") as mock_scan,
    ):
        if scan_result == "timeout":
            mock_scan.side_effect = requests.Timeout
        mock_scan.return_value.status_code = status.HTTP_200_OK
        mock_scan.return_value.json.return_value = {
            "success": True,
            "data": {
                "result": (
                    []
                    if scan_result == "invalid"
                    else [{"is_infected": scan_result == "infected"}]
                ),
            },
        }
        response = client.post(
            reverse("v1:send-email"),
            data={"data": json.dumps(data), "attachments": uploaded_file},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.data == {"started": True}
        mock_scan.assert_not_called()
        mock_send_email.assert_not_called()
        mock_schedule.assert_not_called()
        task, *args = mock_task.call_args.args
        assert args[1] == [("supporting-document.txt", b"file contents", "text/plain")]
        task(*args)

    if scan_enabled:
        mock_scan.assert_called_once()
        assert mock_scan.call_args.kwargs["files"]["FILES"][1] == b"file contents"
    else:
        mock_scan.assert_not_called()

    if scan_enabled and scan_result != "clean":
        mock_send_email.assert_called_once()
        notification = mock_send_email.call_args.args[0]
        assert notification["to"] == [user.email]
        assert notification["attachments"] == []
        assert ("malware" in notification["body"]) == (scan_result == "infected")
        mock_schedule.assert_not_called()
        assert EmailLog.objects.filter(user=user, object_id=lease.id).exists()
        return

    attachments = [("supporting-document.txt", b"file contents", "text/plain")]
    if scheduled:
        mock_send_email.assert_not_called()
        assert mock_schedule.call_count == 2
    else:
        mock_send_email.assert_called_once()
        assert mock_send_email.call_args.args[0]["attachments"] == attachments
        mock_schedule.assert_called_once()
    reminder_call = mock_schedule.call_args_list[-1]
    assert reminder_call.args[1]["attachments"] == []
    if scheduled:
        assert mock_schedule.call_args_list[0].args[1]["attachments"] == attachments


def test_all_attachments_must_be_clean(settings):
    settings.FLAG_FILE_SCAN = True

    with patch("leasing.viewsets.email.scan_file") as mock_scan:
        mock_scan.side_effect = [{"is_infected": False}, {"is_infected": True}]
        with pytest.raises(FileUnsafeError):
            _scan_attachments(
                [
                    ("first.txt", b"first", "text/plain"),
                    ("second.txt", b"second", "text/plain"),
                ]
            )

    assert mock_scan.call_count == 2


@pytest.mark.django_db
def test_queued_email_contains_attachment_bytes(
    admin_client, lease_factory, user_factory
):
    recipient = user_factory(email="recipient@example.com")
    lease = lease_factory()
    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [recipient.id],
        "text": "Test email text",
    }
    uploaded_file = SimpleUploadedFile("test.txt", b"file contents", "text/plain")

    response = admin_client.post(
        reverse("v1:send-email"),
        data={"data": json.dumps(data), "attachments": uploaded_file},
    )

    assert response.status_code == status.HTTP_200_OK
    task = SignedPackage.loads(OrmQ.objects.get().payload)
    assert task["func"] is process_email_request
    assert task["args"][1] == [("test.txt", b"file contents", "text/plain")]
    with (
        patch("leasing.viewsets.email.send_email") as mock_send_email,
        patch("leasing.viewsets.email.schedule") as mock_schedule,
    ):
        task["func"](*task["args"], **task["kwargs"])

    assert mock_send_email.call_args.args[0]["attachments"] == task["args"][1]
    assert mock_schedule.call_args.args[1]["attachments"] == []


@pytest.mark.django_db
@pytest.mark.parametrize("delete_log", [False, True])
def test_queued_email_does_not_depend_on_log(
    admin_client, lease_factory, user_factory, delete_log
):
    recipient = user_factory(email="recipient@example.com")
    lease = lease_factory()
    scheduled_date = timezone.now() + timedelta(days=1)
    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [recipient.id],
        "text": "Original message",
        "scheduled_date": scheduled_date.isoformat(),
    }

    with (
        patch("leasing.viewsets.email.async_task") as mock_task,
        patch("leasing.viewsets.email.schedule") as mock_schedule,
    ):
        response = admin_client.post(
            reverse("v1:send-email"),
            data=json.dumps(data, cls=DjangoJSONEncoder),
            content_type="application/json",
        )
        assert response.status_code == status.HTTP_200_OK
        email_log = EmailLog.objects.get(object_id=lease.id)
        original_body = email_log.text
        if delete_log:
            email_log.delete()
        else:
            email_log.text = "Changed message"
            email_log.scheduled_date = timezone.now() + timedelta(days=7)
            email_log.save()

        task, *args = mock_task.call_args.args
        task(*args)

    initial_schedule, reminder_schedule = mock_schedule.call_args_list
    assert initial_schedule.args[1]["body"] == original_body
    assert initial_schedule.kwargs["next_run"] == scheduled_date
    assert reminder_schedule.args[2] == lease.id


@pytest.mark.django_db
def test_send_email_scheduled(admin_client, user_factory, lease_factory):
    """
    Test sending a scheduled email. Ensures that a reminder email is also following the schedule.
    """
    recipient = user_factory(email="recipient@example.com")
    lease = lease_factory()
    scheduled_date = "2030-01-02T12:00:00Z"
    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [recipient.id],
        "text": "Test email text",
        "scheduled_date": scheduled_date,
    }

    with (
        patch("leasing.viewsets.email.schedule") as mock_schedule,
        patch("leasing.viewsets.email.async_task") as mock_task,
    ):
        response = admin_client.post(
            reverse("v1:send-email"),
            data=json.dumps(data, cls=DjangoJSONEncoder),
            content_type="application/json",
        )
        assert response.data == {"started": True}
        mock_schedule.assert_not_called()
        task, *args = mock_task.call_args.args
        task(*args)

    initial_schedule, reminder_schedule = mock_schedule.call_args_list
    assert initial_schedule.args[0] == "leasing.viewsets.email.send_scheduled_email"
    assert initial_schedule.kwargs == {
        "next_run": datetime(2030, 1, 2, 12, tzinfo=datetime_timezone.utc),
        "schedule_type": "O",
    }
    assert initial_schedule.args[1]["to"] == [recipient.email]
    assert reminder_schedule.args[0] == (
        "leasing.viewsets.email.send_constructability_reminder_email"
    )
    assert reminder_schedule.kwargs == {
        "next_run": datetime(2030, 1, 16, 12, tzinfo=datetime_timezone.utc),
        "schedule_type": "O",
    }
    assert reminder_schedule.args[1]["to"] == [recipient.email]


@pytest.mark.django_db
def test_constructability_reminder_email_sent(
    admin_client, user_factory, lease_test_data
):
    """
    If email type is constructability, a reminder email should be scheduled,
    in addition to the initial email.
    """
    lease = lease_test_data["lease"]
    recipient = user_factory(email="recipient@example.com")
    lease = lease_test_data["lease"]
    data = {
        "type": EmailLogType.CONSTRUCTABILITY,
        "lease": lease.id,
        "recipients": [recipient.id],
        "text": "Test mail text",
    }
    admin_client.login(username="test_user", password="test_password")
    url = reverse("v1:send-email")

    with (
        patch("leasing.viewsets.email.async_task") as mock_task,
        patch("leasing.viewsets.email.send_email") as mock_initial_send,
        patch("leasing.viewsets.email.schedule") as mock_schedule,
    ):
        response = admin_client.post(
            url,
            data=json.dumps(data, cls=DjangoJSONEncoder),
            content_type="application/json",
        )
        assert response.data == {"started": True}
        mock_initial_send.assert_not_called()
        task, *args = mock_task.call_args.args
        task(*args)
        mock_initial_send.assert_called_once()
        mock_schedule.assert_called_once()

        # Reminder email is a follow-up to the initial email; it has similar contents
        initial_send_input = mock_initial_send.call_args_list[0][0][0]
        reminder_schedule_input = mock_schedule.call_args.args[1]

        assert initial_send_input["from_email"] == reminder_schedule_input["from_email"]
        assert initial_send_input["to"] == reminder_schedule_input["to"]
        assert initial_send_input["subject"] in reminder_schedule_input["subject"]
        assert initial_send_input["body"] == reminder_schedule_input["body"]


@pytest.mark.skip
def test_constructability_reminder_email_not_sent(
    admin_client, user_factory, lease_test_data
):
    """
    If email type is not constructability, a reminder email should not be scheduled.

    This test would be useful, but cannot be created at the moment, because
    there is only one EmailLogType defined in the enum, and the view and
    serializer don't allow allow inputs for any other type.

    --> Write this test when more EmailLogTypes are added.
    """
    pass


def test_constructability_reminder_email_conditions(
    admin_client, lease_test_data, lease_area_factory
):
    """
    Constructability reminder email is only sent if any active lease area has
    a polluted land rent condition state that is not READY.
    """
    lease = lease_test_data["lease"]

    email_input_dummy: EmailMessageInput = {
        "from_email": "test@example.com",
        "to": ["recipient@example.com"],
        "subject": "Test constructability email",
        "body": "Test email body",
        "attachments": [],
    }

    # Case 1: All active areas have READY state - no email should be sent
    lease.lease_areas.all().update(
        polluted_land_rent_condition_state=PollutedLandRentConditionState.READY,
        archived_at=None,
    )
    with patch("leasing.viewsets.email.send_email") as mock_send_email:
        send_constructability_reminder_email(email_input_dummy, lease.id)
        mock_send_email.assert_not_called()

    # Case 2: At least one active area has non-READY state - email should be sent
    lease.lease_areas.all().update(
        polluted_land_rent_condition_state=PollutedLandRentConditionState.READY,
        archived_at=None,
    )
    nonready_area = lease.lease_areas.first()
    nonready_area.polluted_land_rent_condition_state = (
        PollutedLandRentConditionState.ASKED
    )
    nonready_area.save()
    with patch("leasing.viewsets.email.send_email") as mock_send_email:
        send_constructability_reminder_email(email_input_dummy, lease.id)
        mock_send_email.assert_called_once_with(email_input_dummy, body_is_html=True)

    # Case 3: Archived areas are ignored, even if they have non-READY state
    lease.lease_areas.all().update(
        polluted_land_rent_condition_state=PollutedLandRentConditionState.READY,
        archived_at=None,
    )
    lease_area_factory(
        lease=lease,
        identifier="archived-area1",
        polluted_land_rent_condition_state=PollutedLandRentConditionState.ASKED,
        archived_at=timezone.now(),
    )
    lease_area_factory(
        lease=lease,
        identifier="archived-area2",
        polluted_land_rent_condition_state=None,
        archived_at=timezone.now(),
    )
    with patch("leasing.viewsets.email.send_email") as mock_send_email:
        send_constructability_reminder_email(email_input_dummy, lease.id)
        mock_send_email.assert_not_called()


@pytest.mark.django_db
def test_constructability_reminder_email_not_sent_for_soft_deleted_lease(
    lease_test_data,
):
    lease = lease_test_data["lease"]
    lease.lease_areas.update(
        polluted_land_rent_condition_state=PollutedLandRentConditionState.ASKED,
        archived_at=None,
    )
    lease.delete()

    email_input: EmailMessageInput = {
        "from_email": "test@example.com",
        "to": ["recipient@example.com"],
        "subject": "Test constructability email",
        "body": "Test email body",
        "attachments": [],
    }

    with patch("leasing.viewsets.email.send_email") as mock_send_email:
        send_constructability_reminder_email(email_input, lease.id)

    assert lease.deleted is not None
    mock_send_email.assert_not_called()
