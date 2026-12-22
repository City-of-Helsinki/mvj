import json
import logging
import sys
from datetime import datetime

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_q.tasks import async_task, schedule
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from file_operations.errors import FileUnsafeError
from file_operations.scanner import scan_file
from file_operations.types import PlattaClamAvResult
from file_operations.viewsets.mixins import MAX_FILE_SIZE_BYTES, MAX_FILE_SIZE_MB
from leasing.enums import EmailLogType, PollutedLandRentConditionState
from leasing.metadata import FieldsMetadata
from leasing.models.email import EmailLog
from leasing.models.lease import Lease
from leasing.permissions import PerMethodPermission
from leasing.serializers.email import SendEmailSerializer
from users.models import User
from utils.email import EmailMessageInput, send_email

logger = logging.getLogger(__name__)
stdout_handler = logging.StreamHandler(stream=sys.stdout)
logger.addHandler(stdout_handler)
logger.setLevel(logging.INFO)


class SendEmailView(APIView):
    permission_classes = (PerMethodPermission,)
    metadata_class = FieldsMetadata
    perms_map = {"POST": ["leasing.view_lease"]}

    def get_view_name(self):
        return _("Send email")

    def get_view_description(self, html=False):
        return _("Send email")

    def post(self, request: Request, format=None):
        request_data = request.data
        email_data = (
            request_data.get("data", request_data)
            if isinstance(request_data, dict)
            else request_data
        )
        if isinstance(email_data, str):
            try:
                email_data = json.loads(email_data)
            except json.JSONDecodeError:
                raise ValidationError({"data": _("Invalid JSON")})

        serializer = SendEmailSerializer(data=email_data)
        serializer.is_valid(raise_exception=True)

        email_type = serializer.validated_data["type"]
        comment = serializer.validated_data["text"]
        lease: Lease = serializer.validated_data["lease"]
        scheduled_date: datetime = serializer.validated_data.get("scheduled_date")
        email_body = self._render_email_body(email_type, lease, request.user, comment)
        uploaded_files: list[UploadedFile] = request.FILES.getlist("attachments")

        attachments = []
        for uploaded_file in uploaded_files:
            validate_uploaded_file_size(uploaded_file)
            attachments.append(
                (
                    uploaded_file.name,
                    uploaded_file.read(),
                    uploaded_file.content_type or "application/octet-stream",
                )
            )

        with transaction.atomic():
            email_log: EmailLog = EmailLog.objects.create(
                type=email_type,
                user=request.user,
                text=email_body,
                content_object=lease,
                scheduled_date=scheduled_date,
            )
            recipients = [
                recipient
                for recipient in serializer.validated_data["recipients"]
                if recipient.email
            ]
            email_log.recipients.add(*recipients)

            async_task(
                process_email_request,
                email_log.pk,
                attachments,
                [recipient.email for recipient in recipients],
                request.user.email,
                str(_("MVJ lease {} {}").format(lease.identifier, email_type)),
                email_body,
                email_type,
                scheduled_date,
                lease.pk,
            )

        result = {"started": True}

        return Response(result, status=status.HTTP_200_OK)

    def options(self, request, *args, **kwargs):
        if self.metadata_class is None:
            return self.http_method_not_allowed(request, *args, **kwargs)

        data = self.metadata_class().determine_metadata(
            request, self, serializer=SendEmailSerializer()
        )

        return Response(data, status=status.HTTP_200_OK)

    def _schedule_constructability_reminder_email(
        self,
        email_input: EmailMessageInput,
        lease_id: int,
        scheduled_date: datetime | None = None,
    ) -> None:
        """Constructability emails come with a reminder email."""
        email_input = email_input.copy()
        email_input["attachments"] = []
        reminder_subject = _("Reminder: {}").format(email_input["subject"])
        email_input["subject"] = reminder_subject
        reminder_time = (scheduled_date or timezone.now()) + relativedelta(days=14)
        schedule(
            "leasing.viewsets.email.send_constructability_reminder_email",
            email_input,
            lease_id,
            next_run=reminder_time,
            schedule_type="O",  # Once
        )

    def _render_email_body(
        self, email_type: EmailLogType, lease: Lease, user: User, comment: str
    ) -> str:
        try:
            template_name, context_builder = EMAIL_TEMPLATES[email_type]
        except KeyError:
            raise NotImplementedError(
                _("No email template is configured for type {email_type}.").format(
                    email_type=email_type
                )
            )

        return render_to_string(template_name, context_builder(lease, user, comment))


def process_email_request(
    email_log_id: int,
    attachments: list[tuple[str, bytes, str]],
    recipients: list[str],
    sender_email: str,
    subject: str,
    body: str,
    email_type: EmailLogType,
    scheduled_date: datetime | None,
    lease_id: int,
) -> None:
    try:
        _scan_attachments(attachments)
    except FileUnsafeError:
        logger.warning("Email %s has an infected attachment", email_log_id)
        _send_scan_failure_email(sender_email, subject)
        return
    except Exception:
        logger.warning("Attachment scanning failed for email %s", email_log_id)
        _send_scan_failure_email(sender_email, subject)
        return

    if scheduled_date and scheduled_date <= timezone.now():
        scheduled_date = None

    for recipient in recipients:
        email_input: EmailMessageInput = {
            "from_email": settings.DEFAULT_NO_REPLY_FROM_EMAIL,
            "to": [recipient],
            "cc": [sender_email] if sender_email else [],
            "subject": subject,
            "body": body,
            "attachments": attachments,
        }
        if scheduled_date:
            schedule(
                "leasing.viewsets.email.send_scheduled_email",
                email_input,
                next_run=scheduled_date,
                schedule_type="O",
            )
        else:
            send_email(email_input, body_is_html=True)

        if email_type == EmailLogType.CONSTRUCTABILITY:
            SendEmailView()._schedule_constructability_reminder_email(
                email_input, lease_id, scheduled_date
            )


def _scan_attachments(attachments: list[tuple[str, bytes, str]]) -> None:
    if getattr(settings, "FLAG_FILE_SCAN", False) is not True:
        return

    for filename, content, content_type in attachments:
        scanning_result: PlattaClamAvResult = scan_file(content)
        if scanning_result["is_infected"]:
            raise FileUnsafeError()


def _send_scan_failure_email(sender_email: str, subject: str) -> None:
    """
    Send a simple notification to constructability email creator if we can't send an email.
    """
    if not sender_email:
        logger.warning(
            "Cannot notify email sender about failed attachment scan: no email address"
        )
        return
    body = _(
        "The email could not be sent because its attachments did not pass the file scan."
    )
    send_email(
        {
            "from_email": settings.DEFAULT_NO_REPLY_FROM_EMAIL,
            "to": [sender_email],
            "subject": str(_("Email not sent: {}").format(subject)),
            "body": str(body),
            "attachments": [],
        }
    )


def validate_uploaded_file_size(uploaded_file: UploadedFile) -> None:
    if uploaded_file.size > MAX_FILE_SIZE_BYTES:
        raise ValidationError(
            {
                "attachments": _(
                    "File '{filename}' exceeds maximum file size of {max_size} MB."
                ).format(filename=uploaded_file.name, max_size=MAX_FILE_SIZE_MB)
            }
        )


def send_scheduled_email(email_input: EmailMessageInput) -> None:
    """Send an email that was scheduled for a specific date."""
    send_email(email_input, body_is_html=True)


def send_constructability_reminder_email(
    email_input: EmailMessageInput, lease_id: int
) -> None:
    """Send a constructability reminder email if necessary."""
    try:
        lease = Lease.objects.get(pk=lease_id)
    except Lease.DoesNotExist:
        logger.warning(
            f"Lease with ID {lease_id} does not exist, or is soft-deleted. Won't send email."
        )
        return

    # If Polluted Land Rent Condition is READY for all active lease area in the lease,
    # there's no need to send a reminder about it.
    if (
        lease.lease_areas.filter(
            archived_at__isnull=True,
        )
        .exclude(
            polluted_land_rent_condition_state=PollutedLandRentConditionState.READY,
        )
        .exists()
    ):
        send_email(email_input, body_is_html=True)


def get_constructability_email_context(lease: Lease, user: User, comment: str) -> dict:
    lease_areas = []
    for area in lease.lease_areas.all():
        addresses = []
        for address in area.addresses.all():
            if not address.address:
                continue
            full_address = address.address
            if address.postal_code or address.city:
                full_address += ", "
            if address.postal_code:
                full_address += f"{address.postal_code} "
            full_address += address.city or ""
            addresses.append(full_address)

        lease_areas.append(
            {
                "identifier": area.identifier,
                "addresses": " - ".join(addresses),
            }
        )

    return {
        "lease_identifier": str(lease.identifier) if lease.identifier else "-",
        "lease_areas": lease_areas,
        "comment": comment,
        "sender_name": user.get_full_name(),
    }


EMAIL_TEMPLATES = {
    EmailLogType.CONSTRUCTABILITY: (
        "email/constructability.html",
        get_constructability_email_context,
    ),
}
