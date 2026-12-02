from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from landuse.models.agreement import DetailedPlan, LandUseAgreement
from landuse.models.contract import Contract
from landuse.models.invoice import (
    Invoice,
    InvoiceItem,
    InvoiceItemType,
    ShadowSalesLedgerEntry,
)
from landuse.models.party import AgreementParty
from landuse.models.payment_schedule import (
    PaymentSchedule,
    PaymentScheduleInstallment,
    PaymentScheduleInstallmentItem,
    PaymentScheduleItemType,
    PaymentScheduleStatus,
)
from landuse.serializers.agreement import InvoiceSerializer, PaymentScheduleSerializer


@pytest.mark.django_db
def test_invoice_total_and_remaining_amount_derive_from_items_and_payments(
    django_assert_num_queries,
):
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    party = AgreementParty.objects.create(agreement=agreement)
    invoice = Invoice.objects.create(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date="2026-12-01",
    )
    assert invoice.total_amount == Decimal("0.00")
    assert invoice.get_remaining_amount() == Decimal("0.00")
    InvoiceItem.objects.bulk_create(
        [
            InvoiceItem(
                invoice=invoice,
                item_type=InvoiceItemType.LAND_USE_COMPENSATION,
                amount=Decimal("1000.25"),
            ),
            InvoiceItem(
                invoice=invoice,
                item_type=InvoiceItemType.INTEREST,
                amount=Decimal("-25.50"),
            ),
        ]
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
    assert "billed_amount" not in data


@pytest.mark.django_db
def test_installment_counts_are_derived_for_schedule_and_invoice():
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    party = AgreementParty.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement)
    schedule = PaymentSchedule.objects.create(
        agreement=agreement, recipient_party=party, contract=contract
    )
    installment = PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule, installment_sequence_number=1, due_date="2026-12-01"
    )
    invoice = Invoice.objects.create(
        agreement=agreement,
        recipient_party=party,
        source_payment_schedule_installment=installment,
        installment_sequence_number=1,
        due_date="2026-12-01",
    )
    standalone_invoice = Invoice.objects.create(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date="2026-12-01",
    )

    assert installment.installment_count_total == 1
    assert invoice.installment_count_total == 1
    assert standalone_invoice.installment_count_total == 1

    second = PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule, installment_sequence_number=2
    )
    data = PaymentScheduleSerializer(schedule).data["installments"]
    assert [row["installment_count_total"] for row in data] == [2, 2]
    assert data[0]["invoice"]["installment_count_total"] == 2
    assert invoice.installment_count_total == 2

    second.delete()
    assert installment.installment_count_total == 1
    assert invoice.installment_count_total == 1


@pytest.mark.django_db
def test_payment_schedule_validates_related_agreement():
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    other_agreement = LandUseAgreement.objects.create(identifier="M-2026-2")
    party = AgreementParty.objects.create(agreement=other_agreement)
    contract = Contract.objects.create(agreement=agreement)
    schedule = PaymentSchedule(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
    )

    with pytest.raises(ValidationError, match="Recipient party must belong"):
        schedule.full_clean()


@pytest.mark.django_db
def test_payment_schedule_transition_rules():
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    party = AgreementParty.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement)
    schedule = PaymentSchedule.objects.create(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
    )

    schedule.submit()
    assert schedule.status == PaymentScheduleStatus.PENDING_APPROVAL

    schedule.reject("Needs correction")
    assert schedule.status == PaymentScheduleStatus.REJECTED
    assert schedule.rejected_reason == "Needs correction"

    schedule.submit()
    schedule.approve()
    assert schedule.status == PaymentScheduleStatus.APPROVED

    with pytest.raises(ValidationError, match="Only pending schedules"):
        schedule.reject("Too late")


@pytest.mark.django_db
def test_payment_schedule_cannot_approve_installment_without_due_date():
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    party = AgreementParty.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement)
    schedule = PaymentSchedule.objects.create(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
        status=PaymentScheduleStatus.PENDING_APPROVAL,
    )
    PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=1,
    )

    with pytest.raises(ValidationError, match="Each installment must have a due date"):
        schedule.approve()


@pytest.mark.django_db
def test_schedule_item_description_is_calculated_and_saved_to_invoice(settings):
    settings.SAP_LANDUSE_VALUES = {"sender_id": "1111", "sales_org": "2222"}
    detailed_plan = DetailedPlan.objects.create(plan_number="12345")
    agreement = LandUseAgreement.objects.create(
        identifier="M-2026-1", detailed_plan=detailed_plan
    )
    party = AgreementParty.objects.create(
        agreement=agreement, name="Original recipient"
    )
    contract = Contract.objects.create(agreement=agreement, contract_number="1234")
    schedule = PaymentSchedule.objects.create(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
        status=PaymentScheduleStatus.PENDING_APPROVAL,
    )
    installment = PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=1,
        due_date="2026-12-01",
    )
    item = PaymentScheduleInstallmentItem.objects.create(
        installment=installment,
        item_type=PaymentScheduleItemType.INCREASE,
        amount="100.00",
    )
    description = (
        "Maankäyttökorvaus M-2026-1, 1234, 12345, 1/1, Original recipient, Korotus"
    )
    assert item.description == description
    assert (
        PaymentScheduleSerializer(schedule).data["installments"][0]["invoice"] is None
    )
    schedule.approve()
    party.name = "Changed recipient"
    party.save()
    installment.due_date = "2026-12-31"
    installment.save()
    item.amount = "999.00"
    item.save()

    invoice = PaymentScheduleSerializer(schedule).data["installments"][0]["invoice"]

    assert invoice["recipient_snapshot"]["name"] == "Original recipient"
    assert invoice["due_date"] == "2026-12-01"
    assert invoice["items"][0]["amount"] == "100.00"
    assert invoice["total_amount"] == "100.00"
    assert invoice["remaining_amount"] == "100.00"
    assert InvoiceItem.objects.get(
        invoice__source_payment_schedule_installment=installment
    ).description == (description)
