import logging
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext as _

from landuse.models.agreement import LandUseAgreement
from landuse.models.contract import Contract
from landuse.models.invoice import (
    Invoice,
    InvoiceItem,
    InvoiceItemType,
    InvoiceStatus,
    InvoiceType,
)
from landuse.models.party import AgreementParty
from laske_export.landuse.invoice_context import render_single_invoice_xml
from utils.mixins import TimeStampedModel

logger = logging.getLogger(__name__)

# English interest calculation method.
# Leap years not considered.
INTEREST_CALCULATION_DAYS_IN_YEAR = 365


class PaymentScheduleItemType(models.TextChoices):
    """
    In Finnish: Maksusuunnitelman erän maksurivin tyyppi
    """

    LAND_USE_COMPENSATION = (
        InvoiceItemType.LAND_USE_COMPENSATION.value,
        InvoiceItemType.LAND_USE_COMPENSATION.label,
    )
    INCREASE = (InvoiceItemType.INCREASE.value, InvoiceItemType.INCREASE.label)
    INTEREST = (InvoiceItemType.INTEREST.value, InvoiceItemType.INTEREST.label)


class PaymentScheduleStatus(models.TextChoices):
    """
    In Finnish: Maksusuunnitelman tila
    """

    DRAFT = ("draft", "Luonnos")
    PENDING_APPROVAL = ("pending_approval", "Odottaa hyväksyntää")
    APPROVED = ("approved", "Hyväksytty")
    REJECTED = ("rejected", "Hylätty")


class PaymentSchedule(TimeStampedModel):
    """
    In Finnish: Maksusuunnitelma
    """

    # In Finnish: Maankäyttösopimus
    agreement = models.ForeignKey(
        LandUseAgreement,
        on_delete=models.CASCADE,
        related_name="payment_schedules",
    )

    # In Finnish: Laskunsaaja
    recipient_party = models.ForeignKey(
        AgreementParty,
        on_delete=models.PROTECT,
        related_name="payment_schedules",
    )

    # In Finnish: Sopimus
    contract = models.ForeignKey(
        Contract,
        on_delete=models.PROTECT,
        related_name="payment_schedules",
    )

    # In Finnish: Tila
    status = models.CharField(
        choices=PaymentScheduleStatus.choices,
        default=PaymentScheduleStatus.DRAFT,
    )

    # In Finnish: Hylkäyksen syy
    rejected_reason = models.TextField(blank=True)

    # In Finnish: Allekirjoituspäivämäärä
    signing_date = models.DateField(null=True, blank=True)

    # In Finnish: Korotusprosentti
    increase_percentage = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
    )

    # In Finnish: Peruskorko
    base_interest_rate = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
    )

    # In Finnish: Korkomarginaali
    interest_margin = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
    )

    if TYPE_CHECKING:
        # Reverse relationships
        installments: models.QuerySet["PaymentScheduleInstallment"]

    @staticmethod
    def get_interest_calculation_days_in_year() -> int:
        """In Finnish: Päiviä vuodessa korkolaskennassa"""
        return INTEREST_CALCULATION_DAYS_IN_YEAR

    def clean(self) -> None:
        errors = {}
        if self.recipient_party_id and self.agreement_id:
            if self.recipient_party.agreement_id != self.agreement_id:
                errors["recipient_party"] = (
                    "Recipient party must belong to the payment schedule agreement."
                )
        if self.contract_id and self.agreement_id:
            if self.contract.agreement_id != self.agreement_id:
                errors["contract"] = (
                    "Contract must belong to the payment schedule agreement."
                )
        if errors:
            raise ValidationError(errors)

    def submit(self) -> None:
        if self.status not in (
            PaymentScheduleStatus.DRAFT,
            PaymentScheduleStatus.REJECTED,
        ):
            raise ValidationError("Only draft or rejected schedules can be submitted.")
        self.status = PaymentScheduleStatus.PENDING_APPROVAL
        self.rejected_reason = ""
        self.save(update_fields=("status", "rejected_reason", "modified_at"))

    @transaction.atomic
    def approve(self) -> None:
        if self.status != PaymentScheduleStatus.PENDING_APPROVAL:
            raise ValidationError("Only pending schedules can be approved.")
        xml_errors: list[str] = []

        for installment in self.installments.filter(invoice__isnull=True):
            if installment.due_date is None:
                raise ValidationError(
                    {"installments": "Each installment must have a due date."}
                )

            invoice = Invoice.objects.create(
                agreement=self.agreement,
                recipient_party=self.recipient_party,
                source_payment_schedule_installment=installment,
                installment_sequence_number=installment.installment_sequence_number,
                installment_count_total=installment.installment_count_total,
                due_date=installment.due_date,
                invoice_type=InvoiceType.LAND_USE_COMPENSATION,
                status=InvoiceStatus.WAITING_TO_BE_SENT,
            )
            InvoiceItem.objects.bulk_create(
                [
                    InvoiceItem(
                        invoice=invoice,
                        item_type=item.item_type,
                        description=item.description,
                        amount=item.amount,
                    )
                    for item in installment.items.all()
                ]
            )
            xml = render_single_invoice_xml(invoice)
            try:
                ElementTree.fromstring(xml.encode("utf-8"))
            except ElementTree.ParseError as error:
                line_number = error.position[0]
                xml_lines = xml.replace("\r\n", "\n").replace("\r", "\n").split("\n")
                xml_line = (
                    xml_lines[line_number - 1]
                    if 0 < line_number <= len(xml_lines)
                    else ""
                )
                logger.error(
                    "Invalid SAP invoice XML for payment schedule %s, invoice %s, "
                    "installment with due date %s: %s",
                    self.pk,
                    invoice.pk,
                    installment.due_date,
                    error,
                )
                xml_errors.append(
                    _(
                        "Generated SAP invoice XML is invalid for installment with due date "
                        "%(installment_due_date)s: %(error)s\n%(xml_line)s"
                    )
                    % {
                        "installment_due_date": installment.due_date,
                        "error": error,
                        "xml_line": xml_line,
                    }
                )

        if xml_errors:
            raise ValidationError(xml_errors)

        self.status = PaymentScheduleStatus.APPROVED
        self.rejected_reason = ""
        self.save(update_fields=("status", "rejected_reason", "modified_at"))

    @transaction.atomic
    def return_to_draft(self) -> None:
        if self.status not in (
            PaymentScheduleStatus.APPROVED,
            PaymentScheduleStatus.PENDING_APPROVAL,
        ):
            raise ValidationError(
                "Only approved or pending schedules can be returned to draft."
            )
        invoices = list(
            Invoice.objects.select_for_update().filter(
                source_payment_schedule_installment__payment_schedule=self
            )
        )
        deletable_ids = [
            invoice.pk
            for invoice in invoices
            if invoice.status == InvoiceStatus.WAITING_TO_BE_SENT
            and invoice.sent_at is None
        ]
        Invoice.objects.filter(pk__in=deletable_ids).delete()
        self.status = PaymentScheduleStatus.DRAFT
        self.rejected_reason = ""
        self.save(update_fields=("status", "rejected_reason", "modified_at"))

    def reject(self, reason: str) -> None:
        if self.status != PaymentScheduleStatus.PENDING_APPROVAL:
            raise ValidationError("Only pending schedules can be rejected.")
        if not reason.strip():
            raise ValidationError(
                {"rejected_reason": "A rejection reason is required."}
            )
        self.status = PaymentScheduleStatus.REJECTED
        self.rejected_reason = reason.strip()
        self.save(update_fields=("status", "rejected_reason", "modified_at"))

    class Meta:
        ordering = ("created_at",)
        permissions = [
            ("approve_paymentschedule", "Can approve payment schedule"),
        ]


class PaymentScheduleInstallment(TimeStampedModel):
    """
    In Finnish: Maksusuunnitelman erä
    """

    # In Finnish: Maksusuunnitelma
    payment_schedule = models.ForeignKey(
        PaymentSchedule,
        on_delete=models.CASCADE,
        related_name="installments",
    )

    # In Finnish: Erän järjestysnumero maksusuunnitelmassa
    installment_sequence_number = models.PositiveSmallIntegerField()

    # In Finnish: Erien lukumäärä yhteensä maksusuunnitelmassa
    installment_count_total = models.PositiveSmallIntegerField()

    # In Finnish: Eräpäivä
    due_date = models.DateField(null=True, blank=True)

    # In Finnish: Koron/korotuksen laskentajakson alkupäivä
    interest_calculation_period_start_date = models.DateField(null=True, blank=True)

    # In Finnish: Koron/korotuksen laskentajakson loppupäivä
    interest_calculation_period_end_date = models.DateField(null=True, blank=True)

    if TYPE_CHECKING:
        # Reverse relationships
        items: models.QuerySet["PaymentScheduleInstallmentItem"]
        invoice: models.QuerySet["Invoice"]

    class Meta:
        ordering = ("installment_sequence_number",)
        constraints = [
            models.UniqueConstraint(
                fields=("payment_schedule", "installment_sequence_number"),
                name="unique_payment_schedule_installment_number",
            )
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        if (
            self.installment_count_total
            and self.installment_sequence_number
            and self.installment_sequence_number > self.installment_count_total
        ):
            raise ValueError(
                "Installment sequence number cannot be greater than the total installment count."
            )

        super().save(*args, **kwargs)


class PaymentScheduleInstallmentItem(TimeStampedModel):
    """
    In Finnish: Maksusuunnitelman erän maksurivi
    """

    # In Finnish: Maksusuunnitelman erä
    installment = models.ForeignKey(
        PaymentScheduleInstallment,
        on_delete=models.CASCADE,
        related_name="items",
    )

    # In Finnish: Maksurivin tyyppi
    item_type = models.CharField(choices=PaymentScheduleItemType)

    # In Finnish: Summa
    amount = models.DecimalField(max_digits=20, decimal_places=2)

    @property
    def description(self) -> str:
        """Generates invoice item description."""
        if self.item_type == PaymentScheduleItemType.LAND_USE_COMPENSATION:
            return "Maksutuotot maankäyttösopimuksista"

        installment = self.installment
        schedule = installment.payment_schedule
        plan_number = (
            schedule.agreement.detailed_plan.plan_number
            if schedule.agreement.detailed_plan
            else ""
        )
        item_type = (
            "Korotus" if self.item_type == PaymentScheduleItemType.INCREASE else "Korko"
        )
        return (
            f"Maankäyttökorvaus {schedule.agreement.identifier}, "
            f"{schedule.contract.contract_number}, {plan_number}, "
            f"{installment.installment_sequence_number}/"
            f"{installment.installment_count_total}, "
            f"{schedule.recipient_party.name}, {item_type}"
        )

    class Meta:
        # Compensation items should globally be listed first, before other kinds of items.
        ordering = (
            models.Case(
                models.When(
                    item_type=PaymentScheduleItemType.LAND_USE_COMPENSATION,
                    then=models.Value(0),
                ),
                default=models.Value(1),
                output_field=models.IntegerField(),
            ),
            # Tie broken by primary keys in case of conflicts to ensure consistent ordering.
            "pk",
        )
