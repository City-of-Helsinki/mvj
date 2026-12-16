from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.utils import timezone

from landuse.models.agreement import LandUseAgreement
from landuse.models.invoice import (
    Invoice,
    InvoiceItem,
    InvoiceItemType,
    InvoiceRecipientSnapshot,
    InvoiceStatus,
    InvoiceType,
    ShadowSalesLedgerEntry,
)
from landuse.models.party import AgreementParty
from landuse.serializers.agreement import InvoiceSerializer


def test_invoice_item_line_text_length_limit():
    field = InvoiceItem._meta.get_field("line_text")
    assert field.clean("x" * 70, None) == "x" * 70
    with pytest.raises(ValidationError):
        field.clean("x" * 71, None)


@pytest.mark.django_db
def test_invoice_construction_and_export_are_the_only_mutations(monkeypatch):
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    party = AgreementParty.objects.create(agreement=agreement, name="Original")
    item = InvoiceItem(
        item_type=InvoiceItemType.INTEREST,
        description="Interest",
        amount=Decimal("3.25"),
    )
    invoice = Invoice.create_with_items(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date=date(2026, 12, 1),
        invoice_type=InvoiceType.LAND_USE_COMPENSATION,
        status=InvoiceStatus.WAITING_TO_BE_SENT,
        items=[item],
    )
    snapshot = invoice.recipient_snapshot

    # Invoice fields and deletion.
    with pytest.raises(ValidationError):
        invoice.due_date = date(2027, 1, 1)
        invoice.save()
    with pytest.raises(ValidationError):
        Invoice.objects.filter(pk=invoice.pk).update(status=InvoiceStatus.OPEN)
    with pytest.raises(ValidationError):
        Invoice.objects.bulk_update([invoice], ["due_date"])
    with pytest.raises(ValidationError):
        Invoice._base_manager.filter(pk=invoice.pk).update(due_date=date(2027, 1, 1))
    with pytest.raises(ValidationError):
        invoice.delete()
    with pytest.raises(ValidationError):
        Invoice.objects.filter(pk=invoice.pk).delete()

    # Invoice item creation, updates and deletion.
    with pytest.raises(ValidationError):
        item.amount = Decimal("99.00")
        item.save()
    with pytest.raises(ValidationError):
        InvoiceItem.objects.filter(pk=item.pk).update(amount=Decimal("99.00"))
    with pytest.raises(ValidationError):
        InvoiceItem.objects.bulk_update([item], ["amount"])
    with pytest.raises(ValidationError):
        invoice.items.create(item_type=InvoiceItemType.INTEREST, amount=1)
    with pytest.raises(ValidationError):
        InvoiceItem.objects.bulk_create([InvoiceItem(invoice=invoice, amount=1)])
    with pytest.raises(ValidationError):
        item.delete()
    with pytest.raises(ValidationError):
        invoice.items.all().delete()

    # Recipient snapshot creation, updates and deletion.
    with pytest.raises(ValidationError):
        snapshot.name = "Changed"
        snapshot.save()
    with pytest.raises(ValidationError):
        InvoiceRecipientSnapshot.objects.filter(pk=snapshot.pk).update(name="Changed")
    with pytest.raises(ValidationError):
        InvoiceRecipientSnapshot.objects.bulk_update([snapshot], ["name"])
    with pytest.raises(ValidationError):
        InvoiceRecipientSnapshot.objects.create(invoice=invoice)
    with pytest.raises(ValidationError):
        snapshot.delete()

    monkeypatch.setattr(Invoice, "generate_sap_xml", lambda self: "<invoice/>")
    invoice.save_sap_xml()
    stale_invoice = Invoice.objects.get(pk=invoice.pk)
    with pytest.raises(ValidationError, match="only be saved once"):
        invoice.save_sap_xml()
    sent_at = timezone.now()
    invoice.mark_exported(sent_at=sent_at)
    invoice.refresh_from_db()
    item.refresh_from_db()
    snapshot.refresh_from_db()
    assert invoice.due_date == date(2026, 12, 1)
    assert invoice.status == InvoiceStatus.OPEN
    assert invoice.sent_at == sent_at
    assert invoice.modified_at == sent_at
    assert invoice.sap_xml == "<invoice/>"
    assert invoice.total_amount == Decimal("3.25")
    assert snapshot.name == "Original"
    with pytest.raises(ValidationError, match="Only unsent"):
        stale_invoice.mark_exported(sent_at=timezone.now())
    invoice.refresh_from_db()
    assert invoice.sap_xml == "<invoice/>"


@pytest.mark.django_db
def test_invoice_construction_rejects_assigned_items_and_export_requires_waiting():
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    party = AgreementParty.objects.create(agreement=agreement)
    values = {
        "agreement": agreement,
        "recipient_party": party,
        "installment_sequence_number": 1,
        "due_date": date(2026, 12, 1),
        "invoice_type": InvoiceType.LAND_USE_COMPENSATION,
    }
    invoice = Invoice.objects.create(**values)
    with pytest.raises(ValidationError, match="new and unassigned"):
        Invoice.create_with_items(items=[InvoiceItem(invoice=invoice)], **values)
    assert Invoice.objects.count() == 1
    with pytest.raises(ValidationError, match="requires XML"):
        invoice.mark_exported(sent_at=timezone.now())
    with pytest.raises(IntegrityError):
        Invoice.create_with_items(
            items=[InvoiceItem(item_type=InvoiceItemType.INTEREST, amount=None)],
            **values,
        )
    assert Invoice.objects.count() == 1


@pytest.mark.django_db
def test_invoice_total_and_remaining_amount_derive_from_items_and_payments(
    django_assert_num_queries,
):
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    party = AgreementParty.objects.create(agreement=agreement)
    empty_invoice = Invoice.objects.create(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date="2026-12-01",
    )
    assert empty_invoice.total_amount == Decimal("0.00")
    assert empty_invoice.get_remaining_amount() == Decimal("0.00")
    invoice = Invoice.create_with_items(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date="2026-12-01",
        items=[
            InvoiceItem(
                item_type=InvoiceItemType.LAND_USE_COMPENSATION,
                line_text="Maankäyttökorvaus, erä 1/1",
                amount=Decimal("1000.25"),
            ),
            InvoiceItem(
                item_type=InvoiceItemType.INTEREST,
                amount=Decimal("-25.50"),
            ),
        ],
    )
    ShadowSalesLedgerEntry.objects.create(
        invoice=invoice, paid_amount=Decimal("100.10"), paid_date="2026-12-02"
    )
    ShadowSalesLedgerEntry.objects.create(
        invoice=invoice, paid_amount=Decimal("10.00"), paid_date="2026-12-02"
    )
    invoice = (
        Invoice.objects.select_related("recipient_snapshot")
        .prefetch_related("items", "payments")
        .get(pk=invoice.pk)
    )
    with django_assert_num_queries(0):
        assert invoice.total_amount == Decimal("974.75")
        assert invoice.get_remaining_amount() == Decimal("864.65")
        data = InvoiceSerializer(invoice).data
    assert data["total_amount"] == "974.75"
    assert data["remaining_amount"] == "864.65"
    assert data["items"][0]["line_text"] == "Maankäyttökorvaus, erä 1/1"
    assert data["items"][1]["line_text"] == ""
    assert "billed_amount" not in data
