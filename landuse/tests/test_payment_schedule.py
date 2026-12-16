from xml.etree import ElementTree

import pytest
from django.core.exceptions import ValidationError

from landuse.models.agreement import DetailedPlan, LandUseAgreement
from landuse.models.contract import Contract
from landuse.models.invoice import (
    Invoice,
    InvoiceItem,
)
from landuse.models.party import AgreementParty
from landuse.models.payment_schedule import (
    PaymentSchedule,
    PaymentScheduleInstallment,
    PaymentScheduleInstallmentItem,
    PaymentScheduleItemType,
    PaymentScheduleStatus,
)
from landuse.serializers.agreement import PaymentScheduleSerializer


@pytest.mark.django_db
def test_installment_counts_are_derived_for_schedule_and_invoice():
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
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
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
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
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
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
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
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
@pytest.mark.parametrize(
    ("item_type", "description", "line_text"),
    [
        (
            PaymentScheduleItemType.LAND_USE_COMPENSATION,
            "Maksutuotot maankäyttösopimuksista",
            "Maankäyttökorvaus, erä 1/2",
        ),
        (PaymentScheduleItemType.INCREASE, "Korotus", ""),
        (PaymentScheduleItemType.INTEREST, "Korko", ""),
    ],
)
def test_schedule_item_description_is_calculated_and_saved_to_invoice(
    settings, item_type, description, line_text
):
    settings.SAP_LANDUSE_VALUES = {"sender_id": "1111", "sales_org": "2222"}
    detailed_plan = DetailedPlan.objects.create(plan_number="12345")
    agreement = LandUseAgreement.objects.create(
        identifier="MA123-1", detailed_plan=detailed_plan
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
    PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=2,
        due_date="2027-01-01",
    )
    item = PaymentScheduleInstallmentItem.objects.create(
        installment=installment,
        item_type=item_type,
        amount="100.00",
    )
    assert item.description == description
    assert item.line_text == line_text
    assert (
        PaymentScheduleSerializer(schedule).data["installments"][0]["invoice"] is None
    )
    assert (
        PaymentScheduleSerializer(schedule).data["installments"][0]["items"][0][
            "line_text"
        ]
        == line_text
    )
    assert (
        PaymentScheduleSerializer(schedule).data["bill_text_preview"]
        == "Maankäyttösopimus: MA123-1\nAsemakaava: 12345"
    )
    schedule.approve()
    approved_invoice = Invoice.objects.get(
        source_payment_schedule_installment=installment
    )
    approved_xml = approved_invoice.sap_xml
    root = ElementTree.fromstring(approved_xml)
    assert root.tag == "SBO_SalesOrder"
    assert root.findtext("OrderParty/PriorityName1") == "Original recipient"
    assert approved_invoice.bill_text == "Maankäyttösopimus: MA123-1\nAsemakaava: 12345"
    assert root.findtext("BillTextL1") == "Maankäyttösopimus: MA123-1"
    assert root.findtext("BillTextL2") == "Asemakaava: 12345"
    assert root.findtext("LineItem/MaterialDescription") == description
    assert root.findtext("LineItem/LineTextL1") == line_text
    assert approved_invoice.items.get().line_text == line_text
    assert all(
        root.findtext(f"LineItem/LineTextL{number}") == "" for number in range(2, 7)
    )
    assert approved_invoice.sent_at is None
    party.name = "Changed recipient"
    party.save()
    installment.due_date = "2026-12-31"
    installment.save()
    item.amount = "999.00"
    item.save()
    PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=3,
        due_date="2027-02-01",
    )
    assert item.line_text == line_text.replace("1/2", "1/3")
    approved_invoice.refresh_from_db()
    assert approved_invoice.sap_xml == approved_xml
    assert approved_invoice.items.get().line_text == line_text
    assert (
        ElementTree.fromstring(approved_invoice.generate_sap_xml()).findtext(
            "LineItem/LineTextL1"
        )
        == line_text
    )

    invoice = PaymentScheduleSerializer(schedule).data["installments"][0]["invoice"]

    assert invoice["recipient_snapshot"]["name"] == "Original recipient"
    assert invoice["due_date"] == "2026-12-01"
    assert invoice["items"][0]["amount"] == "100.00"
    assert invoice["items"][0]["line_text"] == line_text
    assert invoice["total_amount"] == "100.00"
    assert invoice["bill_text"] == approved_invoice.bill_text
    assert invoice["remaining_amount"] == "100.00"
    assert InvoiceItem.objects.get(
        invoice__source_payment_schedule_installment=installment
    ).description == (description)
