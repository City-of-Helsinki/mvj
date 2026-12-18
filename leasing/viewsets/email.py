import json
import logging
import sys
from datetime import datetime

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_q.tasks import schedule
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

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

        attachments = []
        uploaded_file: UploadedFile
        for uploaded_file in request.FILES.getlist("attachments"):
            if uploaded_file.size > MAX_FILE_SIZE_BYTES:
                raise ValidationError(
                    {
                        "attachments": _(
                            "File '{filename}' exceeds maximum file size of {max_size} MB."
                        ).format(filename=uploaded_file.name, max_size=MAX_FILE_SIZE_MB)
                    }
                )
            content_type = uploaded_file.content_type or "application/octet-stream"
            attachments.append((uploaded_file.name, uploaded_file.read(), content_type))

        email_type = serializer.validated_data["type"]
        comment = serializer.validated_data["text"]
        lease: Lease = serializer.validated_data["lease"]
        scheduled_date: datetime = serializer.validated_data.get("scheduled_date")
        email_body = self._render_email_body(email_type, lease, request.user, comment)

        email_log: EmailLog = EmailLog.objects.create(
            type=email_type,
            user=request.user,
            text=email_body,
            content_object=lease,
            scheduled_date=scheduled_date,
        )

        recipient: User
        for recipient in serializer.validated_data["recipients"]:
            if not recipient.email:
                continue

            email_input: EmailMessageInput = {
                "from_email": settings.DEFAULT_NO_REPLY_FROM_EMAIL,
                "to": [recipient.email],
                "cc": [request.user.email] if request.user.email else [],
                "subject": _("MVJ lease {} {}").format(
                    lease.identifier,
                    email_type,
                ),
                "body": email_body,
                "attachments": attachments,
            }

            if scheduled_date:
                schedule(
                    "leasing.viewsets.email.send_scheduled_email",
                    email_input,
                    next_run=scheduled_date,
                    schedule_type="O",  # Once
                )
            else:
                send_email(email_input, body_is_html=True)
            email_log.recipients.add(recipient)

            if email_type == EmailLogType.CONSTRUCTABILITY:
                self._schedule_constructability_reminder_email(
                    email_input, lease.pk, scheduled_date
                )

        result = {"sent": True}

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
