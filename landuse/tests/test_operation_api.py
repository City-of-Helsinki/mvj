import re
from datetime import date
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import Permission
from django.db import models
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from rest_framework import status

from landuse.models.agreement import LandUseAgreement
from landuse.models.contract import Contract
from landuse.models.invoice import (
    INVOICE_STATUSES_BEFORE_SAP_EXPORT,
    Invoice,
    InvoiceItem,
    InvoiceRecipientSnapshot,
    InvoiceStatus,
)
from landuse.models.party import AgreementParty
from landuse.models.payment_schedule import (
    PaymentSchedule,
    PaymentScheduleInstallment,
    PaymentScheduleInstallmentItem,
    PaymentScheduleStatus,
)
from landuse.views.operations import PaymentSchedulePermission
from utils.enums import AuthGroupId as AG

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enable_landuse_api(settings):
    settings.FLAG_LANDUSE_API_ENABLED = True
    settings.SAP_LANDUSE_VALUES = {
        "sender_id": "1111",
        "sales_org": "2222",
    }


def create_agreement_financial_data():
    agreement = LandUseAgreement.objects.create(identifier="M-2026-1")
    party = AgreementParty.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement)
    schedule = PaymentSchedule.objects.create(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
        status=PaymentScheduleStatus.PENDING_APPROVAL,
    )
    invoice = Invoice.objects.create(
        agreement=agreement,
        recipient_party=party,
        installment_sequence_number=1,
        due_date=date(2026, 12, 1),
    )
    return schedule, invoice


def get_landuse_permission(codename):
    return Permission.objects.get(content_type__app_label="landuse", codename=codename)


def clear_permission_cache(user):
    for attribute in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        user.__dict__.pop(attribute, None)


def test_operation_permissions_deny_unrecognized_actions(rf, user_factory):
    request = rf.post("/")
    request.user = user_factory(is_superuser=True)
    view = type("View", (), {"action": "unrecognized_action"})()

    assert PaymentSchedulePermission().has_permission(request, view) is False


def test_approve_payment_schedule_requires_operation_permission(client, user_factory):
    schedule, _ = create_agreement_financial_data()
    user = user_factory()
    user.user_permissions.add(get_landuse_permission("view_paymentschedule"))
    client.force_login(user)
    url = reverse("v1:landuse:payment-schedule-approve", args=(schedule.pk,))

    forbidden_response = client.post(url)
    user.user_permissions.add(get_landuse_permission("approve_paymentschedule"))
    clear_permission_cache(user)
    allowed_response = client.post(url)

    assert forbidden_response.status_code == status.HTTP_403_FORBIDDEN
    assert allowed_response.status_code == status.HTTP_200_OK
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.APPROVED


def test_approve_payment_schedule_rejects_invalid_invoice_xml(
    admin_client, caplog, monkeypatch
):
    render_xml = Mock(
        side_effect=[
            "<LineTextL1>Invalid\x01item</LineTextL1>",
            "<LineTextL1>Valid item</LineTextL1>",
            "<LineTextL1>Invalid\x02item</LineTextL1>",
        ]
    )
    monkeypatch.setattr(
        "landuse.models.payment_schedule.render_single_invoice_xml", render_xml
    )
    schedule, _ = create_agreement_financial_data()
    for sequence_number in range(1, 4):
        installment = PaymentScheduleInstallment.objects.create(
            payment_schedule=schedule,
            installment_sequence_number=sequence_number,
            due_date=date(2026, 12, sequence_number),
        )
        PaymentScheduleInstallmentItem.objects.create(
            installment=installment,
            item_type="land_use_compensation",
            amount="100.00",
        )

    response = admin_client.post(
        reverse("v1:landuse:payment-schedule-approve", args=(schedule.pk,))
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    messages = response.json()
    assert isinstance(messages, list)
    assert render_xml.call_count == 3
    log_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "landuse.models.payment_schedule"
        and record.levelname == "ERROR"
    ]
    for message, log_message, due_date, invalid_character in zip(
        messages,
        log_messages,
        ("2026-12-01", "2026-12-03"),
        ("\x01", "\x02"),
        strict=True,
    ):
        summary, xml_line = message.split("\n", 1)
        position = re.search(
            rf"{due_date}: not well-formed \(invalid token\): line 1, column (\d+)$",
            summary,
        )
        assert position is not None
        assert xml_line == f"<LineTextL1>Invalid{invalid_character}item</LineTextL1>"
        assert xml_line[int(position[1])] == invalid_character
        assert log_message.startswith(
            f"Invalid SAP invoice XML for payment schedule {schedule.pk}, invoice "
        )
        assert log_message.endswith(f"installment with due date {position[0]}")
        assert xml_line not in log_message
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.PENDING_APPROVAL
    assert not Invoice.objects.filter(
        source_payment_schedule_installment__payment_schedule=schedule
    ).exists()


@pytest.mark.parametrize(
    "guarded_property",
    [
        "sent_at",
        *(
            status
            for status, _ in InvoiceStatus.choices
            if status not in INVOICE_STATUSES_BEFORE_SAP_EXPORT
        ),
    ],
)
def test_schedule_transitions_are_rejected_when_all_installment_invoices_were_sent(
    admin_client, guarded_property
):
    schedule, _ = create_agreement_financial_data()
    PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=1,
        due_date=date(2026, 1, 1),
    )
    schedule.approve()
    invoice = Invoice.objects.get(
        source_payment_schedule_installment__payment_schedule=schedule
    )
    # Test either the sent_at timestamp or the invoice status, because either can reject the transition.
    if guarded_property == "sent_at":
        values = {"sent_at": timezone.now()}
    else:
        values = {"status": guarded_property}
    models.QuerySet.update(Invoice.objects.filter(pk=invoice.pk), **values)

    transitions = (
        ("submit", PaymentScheduleStatus.DRAFT, {}),
        ("approve", PaymentScheduleStatus.PENDING_APPROVAL, {}),
        ("return-to-draft", PaymentScheduleStatus.APPROVED, {}),
        ("reject", PaymentScheduleStatus.PENDING_APPROVAL, {"reason": "Not approved"}),
    )
    for action, initial_status, data in transitions:
        PaymentSchedule.objects.filter(pk=schedule.pk).update(status=initial_status)

        response = admin_client.post(
            reverse(f"v1:landuse:payment-schedule-{action}", args=(schedule.pk,)),
            data,
            headers={"Accept-Language": "en"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST

        assert response.json() == {
            "detail": (
                f"Unable to do {action} for this schedule. "
                "All invoices for this payment schedule have already been sent to SAP."
            ).replace("return-to-draft", "return_to_draft")
        }

        schedule.refresh_from_db()
        assert schedule.status == initial_status


def test_schedule_transition_is_allowed_when_an_installment_has_no_invoice(
    admin_client,
):
    schedule, _ = create_agreement_financial_data()
    installments = [
        PaymentScheduleInstallment.objects.create(
            payment_schedule=schedule,
            installment_sequence_number=sequence_number,
            due_date=date(2026, 1, 1),
        )
        for sequence_number in (1, 2)
    ]
    invoice = Invoice.objects.create(
        agreement=schedule.agreement,
        recipient_party=schedule.recipient_party,
        source_payment_schedule_installment=installments[0],
        installment_sequence_number=1,
        due_date=date(2026, 1, 1),
    )
    models.QuerySet.update(
        Invoice.objects.filter(pk=invoice.pk), status=InvoiceStatus.OPEN
    )

    response = admin_client.post(
        reverse("v1:landuse:payment-schedule-approve", args=(schedule.pk,))
    )

    assert response.status_code == status.HTTP_200_OK
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.APPROVED
    assert schedule.installments.count() == 2
    assert (
        Invoice.objects.filter(
            source_payment_schedule_installment__payment_schedule=schedule
        ).count()
        == 2
    )
    invoice.refresh_from_db()
    assert invoice.status == InvoiceStatus.OPEN


@pytest.mark.parametrize(
    "route", ["invoice-list", "invoice-detail", "invoice-send-to-sap"]
)
def test_standalone_invoice_routes_are_removed(route):
    with pytest.raises(NoReverseMatch):
        reverse(f"v1:landuse:{route}", args=() if route == "invoice-list" else (1,))


def test_invoice_and_components_are_read_only_in_api_and_admin(admin_client):
    schedule, invoice = create_agreement_financial_data()
    invoice = Invoice.create_with_items(
        agreement=schedule.agreement,
        recipient_party=schedule.recipient_party,
        installment_sequence_number=1,
        due_date=date(2026, 12, 1),
        items=[
            InvoiceItem(
                item_type="land_use_compensation",
                description="Original",
                amount="100.00",
            )
        ],
    )
    item = invoice.items.get()
    invoice_url = reverse(
        "v1:landuse:agreement-invoices", args=(schedule.agreement_id,)
    )
    response = admin_client.get(invoice_url)
    assert response.status_code == status.HTTP_200_OK
    data = next(row for row in response.json()["results"] if row["id"] == invoice.pk)
    assert data["total_amount"] == "100.00"
    assert data["remaining_amount"] == "100.00"
    assert "billed_amount" not in data
    assert (
        admin_client.put(invoice_url, [], content_type="application/json").status_code
        == 405
    )

    objects = (
        ("invoice", invoice.pk),
        ("invoiceitem", item.pk),
        ("invoicerecipientsnapshot", invoice.recipient_snapshot.pk),
    )
    for model_name, pk in objects:
        detail = reverse(f"admin:landuse_{model_name}_change", args=(pk,))
        assert admin_client.get(detail).status_code == status.HTTP_200_OK
        assert admin_client.post(detail, {"amount": "999.00"}).status_code == 403
        delete = reverse(f"admin:landuse_{model_name}_delete", args=(pk,))
        assert admin_client.post(delete, {"post": "yes"}).status_code == 403
        add = reverse(f"admin:landuse_{model_name}_add")
        assert admin_client.post(add, {}).status_code == 403

    invoice.refresh_from_db()
    item.refresh_from_db()
    assert invoice.total_amount == 100
    assert item.description == "Original"
    assert item.amount == 100


@pytest.mark.parametrize("schedule_status", ["approved", "pending_approval"])
def test_return_to_draft_preserves_sent_installments_and_reapproves_only_editable(
    admin_client, client, user_factory, schedule_status
):
    schedule, _ = create_agreement_financial_data()
    for sequence_number in (1, 2, 3):
        PaymentScheduleInstallment.objects.create(
            payment_schedule=schedule,
            installment_sequence_number=sequence_number,
            due_date=date(2026, 1, 1),
        )
    PaymentScheduleInstallmentItem.objects.create(
        installment=schedule.installments.get(installment_sequence_number=2),
        item_type="interest",
        amount="10.00",
    )
    schedule.approve()
    installments = list(schedule.installments.order_by("installment_sequence_number"))
    sent_invoice = installments[0].invoice
    sent_invoice.mark_exported(xml="<invoice/>", sent_at=timezone.now())
    retained_invoice = installments[2].invoice
    models.QuerySet.update(
        Invoice.objects.filter(pk=retained_invoice.pk), status=InvoiceStatus.OPEN
    )
    deleted_invoice_id = installments[1].invoice.pk
    deleted_item_id = installments[1].invoice.items.get().pk
    deleted_snapshot_id = installments[1].invoice.recipient_snapshot.pk
    schedule.status = schedule_status
    schedule.save()
    url = reverse("v1:landuse:payment-schedule-return-to-draft", args=(schedule.pk,))
    client.force_login(user_factory())
    assert client.post(url).status_code == status.HTTP_403_FORBIDDEN

    response = admin_client.post(url)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "draft"
    assert response.json()["installments"][1]["invoice"] is None
    assert not Invoice.objects.filter(pk=deleted_invoice_id).exists()
    assert not InvoiceItem.objects.filter(pk=deleted_item_id).exists()
    assert not InvoiceRecipientSnapshot.objects.filter(pk=deleted_snapshot_id).exists()
    assert Invoice.objects.filter(pk=sent_invoice.pk).exists()
    assert Invoice.objects.filter(pk=retained_invoice.pk).exists()
    assert admin_client.post(url).status_code == status.HTTP_400_BAD_REQUEST
    write_url = reverse(
        "v1:landuse:agreement-payment-schedules", args=(schedule.agreement_id,)
    )
    assert (
        admin_client.put(write_url, [], content_type="application/json").status_code
        == status.HTTP_400_BAD_REQUEST
    )
    payload = {
        "id": schedule.pk,
        "recipient_party": schedule.recipient_party_id,
        "contract": schedule.contract_id,
        "installments": [
            {
                "id": installments[0].pk,
                "installment_sequence_number": 1,
                "installment_count_total": 3,
                "due_date": "2027-01-01",
                "items": [],
            }
        ],
    }
    response = admin_client.put(write_url, [payload], content_type="application/json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    payload["installments"] = [
        {
            "id": installments[1].pk,
            "installment_sequence_number": 2,
            "installment_count_total": 3,
            "due_date": "2027-01-01",
            "items": [],
        }
    ]
    assert (
        admin_client.put(
            write_url, [payload], content_type="application/json"
        ).status_code
        == status.HTTP_200_OK
    )
    installments[0].refresh_from_db()
    assert schedule.installments.count() == 3
    schedule.refresh_from_db()
    schedule.submit()
    schedule.approve()
    assert (
        Invoice.objects.filter(
            source_payment_schedule_installment__payment_schedule=schedule
        ).count()
        == 3
    )
    assert (
        schedule.installments.get(pk=installments[0].pk).invoice.pk == sent_invoice.pk
    )
    assert (
        schedule.installments.get(pk=installments[1].pk).invoice.pk
        != deleted_invoice_id
    )


def test_billing_role_can_reject_but_cannot_edit_schedule(client, tab_role_user):
    schedule, _ = create_agreement_financial_data()
    user = tab_role_user(AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA)
    client.force_login(user)
    url = reverse("v1:landuse:payment-schedule-reject", args=(schedule.pk,))
    assert client.post(url, {"reason": ""}).status_code == status.HTTP_400_BAD_REQUEST
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.PENDING_APPROVAL
    response = client.post(url, {"reason": "Incorrect amount"})
    assert response.status_code == status.HTTP_200_OK
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.REJECTED
    assert schedule.rejected_reason == "Incorrect amount"
    response = client.put(
        reverse(
            "v1:landuse:agreement-payment-schedules", args=(schedule.agreement_id,)
        ),
        [],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert PaymentSchedule.objects.filter(pk=schedule.pk).exists()


@pytest.mark.parametrize("operation", ["approve", "reject"])
def test_schedule_change_permission_does_not_authorize_approval(
    client, user_factory, operation
):
    schedule, _ = create_agreement_financial_data()
    user = user_factory(is_superuser=False)
    user.user_permissions.add(get_landuse_permission("change_tab_payment_schedules"))
    client.force_login(user)
    response = client.post(
        reverse(f"v1:landuse:payment-schedule-{operation}", args=(schedule.pk,)),
        {"reason": "Not authorized"},
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    schedule.refresh_from_db()
    assert schedule.status == PaymentScheduleStatus.PENDING_APPROVAL


@pytest.mark.parametrize(
    "role",
    [
        AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA,
        AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
    ],
)
def test_operation_reads_use_tab_permissions(client, tab_role_user, role):
    schedule, _ = create_agreement_financial_data()
    client.force_login(tab_role_user(role))
    assert (
        client.get(reverse("v1:landuse:payment-schedule-list")).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.get(
            reverse("v1:landuse:payment-schedule-detail", args=(schedule.pk,))
        ).status_code
        == status.HTTP_200_OK
    )


@pytest.mark.parametrize(
    "role",
    [
        AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA,
        AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
    ],
)
def test_schedule_submission_uses_tab_change_permission(client, tab_role_user, role):
    schedule, _ = create_agreement_financial_data()
    schedule.status = PaymentScheduleStatus.DRAFT
    schedule.save()
    client.force_login(tab_role_user(role))
    response = client.post(
        reverse("v1:landuse:payment-schedule-submit", args=(schedule.pk,))
    )
    allowed = role in (
        AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
    )
    assert response.status_code == (
        status.HTTP_200_OK if allowed else status.HTTP_403_FORBIDDEN
    )
    schedule.refresh_from_db()
    assert schedule.status == (
        PaymentScheduleStatus.PENDING_APPROVAL
        if allowed
        else PaymentScheduleStatus.DRAFT
    )
