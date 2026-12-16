import logging
from collections.abc import Collection, Iterable
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext as _
from sequences import get_next_value

from landuse.models.agreement import LandUseAgreement
from landuse.models.party import (
    AgreementParty,
    BillingDetails,
    BillingDetailsBase,
    PartyDetailsBase,
)
from utils.mixins import TimeStampedModel

logger = logging.getLogger(__name__)


class InvoiceType(models.TextChoices):
    LAND_USE_COMPENSATION = ("land_use_compensation", "Maankäyttökorvaus")
    PENALTY = ("penalty", "Sakko")


class InvoiceStatus(models.TextChoices):
    DRAFT = ("draft", "Luonnos")
    WAITING_TO_BE_SENT = ("waiting_to_be_sent", "Odottaa lähettämistä")
    OPEN = ("open", "Avoin")
    PAID = ("paid", "Maksettu")
    CREDITED = ("credited", "Hyvitetty")


INVOICE_STATUSES_BEFORE_SAP_EXPORT = (
    InvoiceStatus.DRAFT,
    InvoiceStatus.WAITING_TO_BE_SENT,
)


class InvoiceItemType(models.TextChoices):
    LAND_USE_COMPENSATION = (
        "land_use_compensation",
        "Maankäyttökorvaus",
    )
    INCREASE = ("increase", "Korotus")
    INTEREST = ("interest", "Korko")
    PENALTY = ("penalty", "Sakko")


class ImmutableInvoiceQuerySet(models.QuerySet[Any]):
    def update(self, **kwargs: Any) -> int:
        raise ValidationError("Invoice data cannot be updated directly.")

    def bulk_update(
        self, objs: Iterable[Any], fields: Iterable[str], batch_size: int | None = None
    ) -> int:
        raise ValidationError("Invoice data cannot be updated directly.")

    def bulk_create(
        self,
        objs: Iterable[Any],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> list[Any]:
        raise ValidationError("Invoice data cannot be created in bulk directly.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ValidationError("Invoice data cannot be deleted directly.")


class Invoice(TimeStampedModel):
    """
    In Finnish: Lasku
    """

    # In Finnish: Maankäyttösopimus
    agreement = models.ForeignKey(
        LandUseAgreement,
        on_delete=models.PROTECT,
        related_name="invoices",
    )

    # Connects an approved preview invoice to the actual invoice created from it.
    source_payment_schedule_installment = models.OneToOneField(
        "landuse.PaymentScheduleInstallment",
        on_delete=models.PROTECT,
        related_name="invoice",
        null=True,
        blank=True,
    )

    # In Finnish: Laskunsaajaosapuoli
    recipient_party = models.ForeignKey(
        AgreementParty,
        on_delete=models.PROTECT,
        related_name="invoices",
    )

    # In Finnish: Erän järjestysnumero laskusarjassa
    installment_sequence_number = models.PositiveSmallIntegerField()

    # In Finnish: Eräpäivä
    due_date = models.DateField(null=False)

    # In Finnish: Laskun tunniste
    invoice_identifier = models.PositiveIntegerField(unique=True, editable=False)

    # In Finnish: Laskun tyyppi
    invoice_type = models.CharField(choices=InvoiceType, blank=True)

    # In Finnish: Laskun tila
    status = models.CharField(
        choices=InvoiceStatus,
        default=InvoiceStatus.DRAFT,
    )

    # In Finnish: Lähetetty SAP:iin
    sent_at = models.DateTimeField(null=True, blank=True)

    # In Finnish: SAP-integraation XML-dokumentin sisältö
    sap_xml = models.TextField(null=True, blank=True)

    # In Finnish: Laskun otsikkotiedot
    bill_text = models.TextField(blank=True, editable=False)

    objects = ImmutableInvoiceQuerySet.as_manager()

    if TYPE_CHECKING:
        # Reverse relationships
        payments: models.QuerySet["ShadowSalesLedgerEntry"]
        items: models.QuerySet["InvoiceItem"]
        recipient_snapshot: "InvoiceRecipientSnapshot"

    @property
    def installment_count_total(self) -> int:
        installment = self.source_payment_schedule_installment
        return installment.installment_count_total if installment is not None else 1

    @property
    def total_amount(self) -> Decimal:
        return sum((item.amount for item in self.items.all()), Decimal("0.00"))

    @transaction.atomic
    def save(self, *args: Any, **kwargs: Any) -> None:
        is_creating = self._state.adding
        if not is_creating:
            raise ValidationError("Invoice data cannot be updated directly.")

        if self.invoice_identifier is not None:
            raise ValidationError(
                {
                    "invoice_identifier": "Invoice identifiers are generated automatically."
                }
            )

        if self.status not in INVOICE_STATUSES_BEFORE_SAP_EXPORT:
            raise ValidationError("New invoices must have an unsent status.")

        if self.sent_at is not None or self.sap_xml is not None:
            raise ValidationError("New invoices cannot have export data.")

        self.invoice_identifier = get_next_value(
            "landuse_invoice_identifiers", initial_value=1_000_000_000
        )

        from laske_export.landuse.invoice_context import build_bill_text

        self.bill_text = build_bill_text(self.agreement)
        super().save(*args, **kwargs)

        InvoiceRecipientSnapshot._create_for_invoice(self)

    @classmethod
    @transaction.atomic
    def create_with_items(
        cls, *, items: list["InvoiceItem"], **values: Any
    ) -> "Invoice":
        """The only supported way to create an invoice with items."""
        if any(not item._state.adding or item.invoice_id is not None for item in items):
            raise ValidationError("Invoice items must be new and unassigned.")

        invoice = cls.objects.create(**values)
        for item in items:
            item.invoice = invoice

        models.QuerySet.bulk_create(InvoiceItem.objects.all(), items)
        return invoice

    def generate_sap_xml(self) -> str:
        from laske_export.landuse.invoice_context import render_single_invoice_xml

        return render_single_invoice_xml(self, include_container=False)

    def _validate_sap_xml(self, xml: str) -> None:
        try:
            ElementTree.fromstring(xml.encode("utf-8"))
        except ElementTree.ParseError as error:
            line_number = error.position[0]
            xml_lines = xml.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            xml_line = (
                xml_lines[line_number - 1] if 0 < line_number <= len(xml_lines) else ""
            )
            installment = self.source_payment_schedule_installment
            logger.error(
                "Invalid SAP invoice XML for payment schedule %s, invoice %s, "
                "installment with due date %s: %s",
                installment.payment_schedule_id if installment else None,
                self.pk,
                self.due_date,
                error,
            )
            raise ValidationError(
                _(
                    "Generated SAP invoice XML is invalid for installment with due date "
                    "%(installment_due_date)s: %(error)s\n%(xml_line)s"
                )
                % {
                    "installment_due_date": self.due_date,
                    "error": error,
                    "xml_line": xml_line,
                }
            ) from error

    def save_sap_xml(self) -> None:
        """Generate, validate and persist the invoice's SAP XML snapshot."""
        xml = self.generate_sap_xml()
        self._validate_sap_xml(xml)

        eligible = Invoice.objects.filter(
            pk=self.pk,
            status=InvoiceStatus.WAITING_TO_BE_SENT,
            sent_at__isnull=True,
            sap_xml__isnull=True,
        )
        updated = models.QuerySet.update(
            eligible, sap_xml=xml
        )  # bypasses the save() restriction
        if updated != 1:
            raise ValidationError(
                "SAP XML can only be saved once for an unsent invoice."
            )
        self.sap_xml = xml

    def mark_exported(self, *, sent_at: datetime) -> None:
        """Update invoice fields to mark the invoice as exported."""
        if not self.sap_xml or sent_at is None:
            raise ValidationError("Export requires XML and a sending time.")

        eligible = Invoice.objects.filter(
            pk=self.pk,
            status=InvoiceStatus.WAITING_TO_BE_SENT,
            invoice_type=InvoiceType.LAND_USE_COMPENSATION,
            sent_at__isnull=True,
            sap_xml__isnull=False,
        ).exclude(sap_xml="")
        updated = models.QuerySet.update(
            eligible,
            status=InvoiceStatus.OPEN,
            sent_at=sent_at,
            modified_at=sent_at,
        )
        if updated != 1:
            raise ValidationError("Only unsent waiting invoices can be exported.")

        self.status = InvoiceStatus.OPEN
        self.sent_at = sent_at
        self.modified_at = sent_at

    @classmethod
    @transaction.atomic
    def _delete_unsent_for_schedule(cls, schedule_id: int) -> None:
        """Delete all unsent invoices for a given payment schedule."""
        invoices = cls.objects.select_for_update().filter(
            source_payment_schedule_installment__payment_schedule_id=schedule_id,
            status=InvoiceStatus.WAITING_TO_BE_SENT,
            sent_at__isnull=True,
        )
        ids = list(invoices.values_list("pk", flat=True))
        models.QuerySet.delete(cls.objects.filter(pk__in=ids))

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise ValidationError("Invoices cannot be deleted directly.")

    def clean(self) -> None:
        """Validate invoice fields before saving."""
        if (
            self.recipient_party_id
            and self.agreement_id
            and self.recipient_party.agreement_id != self.agreement_id
        ):
            raise ValidationError(
                {
                    "recipient_party": (
                        "Recipient party must belong to the invoice agreement."
                    )
                }
            )

    def get_remaining_amount(self) -> Decimal:
        """How much is left unpaid on this invoice."""
        paid_amount = sum(
            (payment.paid_amount for payment in self.payments.all()), Decimal("0.00")
        )
        return self.total_amount - paid_amount

    class Meta:
        base_manager_name = "objects"
        permissions = [
            ("send_invoice_to_sap", "Can send invoice to SAP"),
        ]


class InvoiceRecipientSnapshot(PartyDetailsBase, BillingDetailsBase):
    """Recipient and billing details as they were when the invoice was created."""

    invoice = models.OneToOneField(
        Invoice,
        on_delete=models.CASCADE,
        related_name="recipient_snapshot",
    )
    objects = ImmutableInvoiceQuerySet.as_manager()

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise ValidationError("Invoice recipient snapshots cannot be changed.")

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise ValidationError("Invoice recipient snapshots cannot be deleted directly.")

    @classmethod
    def _create_for_invoice(cls, invoice: Invoice) -> "InvoiceRecipientSnapshot":
        recipient = invoice.recipient_party.get_primary_invoice_recipient()
        snapshot_values = {
            str(field.name): getattr(recipient, str(field.name))
            for field in PartyDetailsBase._meta.get_fields()
        }

        try:
            billing_details: BillingDetails | None = (
                invoice.recipient_party.billing_details
            )
        except BillingDetails.DoesNotExist:
            # Currently the BillingDetails model contains only optional fields.
            pass
        else:
            snapshot_values.update(
                {
                    str(field.name): getattr(billing_details, str(field.name))
                    for field in BillingDetailsBase._meta.get_fields()
                }
            )

        snapshot = cls(invoice=invoice, **snapshot_values)
        models.Model.save(snapshot, force_insert=True)
        return snapshot

    class Meta:
        base_manager_name = "objects"


class InvoiceItem(TimeStampedModel):
    """
    In Finnish: Laskurivi
    """

    # In Finnish: Lasku
    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="items",
    )

    # In Finnish: Laskurivin tyyppi
    item_type = models.CharField(choices=InvoiceItemType)

    # In Finnish: Selite
    description = models.TextField(blank=True)

    # In Finnish: Laskurivin teksti
    line_text = models.CharField(max_length=70, blank=True, editable=False)

    # In Finnish: Summa
    amount = models.DecimalField(max_digits=20, decimal_places=2)

    objects = ImmutableInvoiceQuerySet.as_manager()

    def save(self, *args: Any, **kwargs: Any) -> None:
        raise ValidationError("Invoice items cannot be changed directly.")

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise ValidationError("Invoice items cannot be deleted directly.")

    class Meta:
        base_manager_name = "objects"
        # Compensation items should globally be listed first, before other kinds of items.
        ordering = (
            models.Case(
                models.When(
                    item_type=InvoiceItemType.LAND_USE_COMPENSATION,
                    then=models.Value(0),
                ),
                default=models.Value(1),
                output_field=models.IntegerField(),
            ),
            # Tie broken by primary keys in case of conflicts to ensure consistent ordering.
            "pk",
        )


class ShadowSalesLedgerEntry(TimeStampedModel):
    """
    A payment reported by the master ledger system (SAP) for an invoice.

    In Finnish: Varjoreskontran maksusuoritus
    """

    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="payments",
    )

    # In Finnish: Maksettu määrä
    paid_amount = models.DecimalField(max_digits=20, decimal_places=2)

    # In Finnish: Maksettu päivämäärällä
    paid_date = models.DateField()

    # In Finnish: Arkistointitunnus
    filing_code = models.CharField(max_length=35, blank=True)
