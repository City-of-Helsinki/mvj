import logging
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from dateutil.relativedelta import relativedelta
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import models
from django.utils import timezone

from landuse.models.agreement import AgreementPreparer, DetailedPlan, LandUseAgreement
from landuse.models.contract import Contract
from landuse.models.invoice import (
    Invoice,
    InvoiceItem,
    InvoiceItemType,
    InvoiceStatus,
    InvoiceType,
)
from landuse.models.party import AgreementParty, BillingDetails
from landuse.models.payment_schedule import PaymentSchedule, PaymentScheduleInstallment
from laske_export.landuse import invoice_context
from laske_export.landuse.invoice_context import (
    render_invoices_xml,
    render_single_invoice_xml,
)
from laske_export.models import LanduseInvoiceExportLog

FIXED_TODAY = date(2026, 1, 31)


@pytest.mark.parametrize(
    ("context_type", "schema_group", "fields"),
    [
        (
            invoice_context.SapSalesOrderContext,
            None,
            {
                "sender_id": "SenderId",
                "reference": "Reference",
                "reference_text": "ReferenceText",
                "payment_reference": "PaymentReference",
                "contract_number": "ContractNumber",
                "order_type": "OrderType",
                "sales_org": "SalesOrg",
                "distribution_channel": "DistributionChannel",
                "division": "Division",
                "sales_office": "SalesOffice",
                "po_number": "PONumber",
                "pmntterm": "PMNTTERM",
                "billing_date": "BillingDate",
            },
        ),
        (
            invoice_context.SapLineItemContext,
            "LineItem",
            {
                "quantity": "Quantity",
                "net_price": "NetPrice",
                "material": "Material",
                "material_description": "MaterialDescription",
                "line_text": "LineTextL1",
                "wbs_element": "WBS_Element",
            },
        ),
        (
            invoice_context.SapPartyContext,
            "OrderParty",
            {
                "sap_customer_id": "SAPCustomerID",
                "customer_id": "CustomerID",
                "customer_yid": "CustomerYID",
                "customer_ovt": "CustomerOVT",
                "city": "PriorityCity",
                "postal_code": "PriorityPostalcode",
            },
        ),
    ],
)
def test_context_length_limits_match_xsd(context_type, schema_group, fields):
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "landuse"
        / "S4_SBO_SalesOrderContainer.xsd"
    )
    schema = ElementTree.parse(schema_path)
    namespaces = {"xs": "http://www.w3.org/2001/XMLSchema"}
    sequence = schema.find(
        './/xs:complexType[@name="SBO_SalesOrderType"]'
        "/xs:complexContent/xs:extension/xs:sequence",
        namespaces,
    )
    if schema_group:
        sequence = sequence.find(
            f'xs:element[@name="{schema_group}"]/xs:complexType/xs:sequence',
            namespaces,
        )
    for field_name, element_name in fields.items():
        max_length = sequence.find(
            f'xs:element[@name="{element_name}"]/xs:simpleType/'
            "xs:restriction/xs:maxLength",
            namespaces,
        )
        assert context_type.MAX_LENGTHS[field_name] == int(max_length.attrib["value"])


def test_wrap_sap_text_wraps_pads_and_warns_on_overflow(caplog):
    caplog.set_level(logging.WARNING, logger="laske_export.landuse.invoice_context")
    wrapped = invoice_context._wrap_sap_text(
        "one two three", line_length=5, line_count=4
    )

    assert wrapped == ("one ", "two ", "three", "")
    assert not caplog.text

    caplog.clear()
    wrapped = invoice_context._wrap_sap_text(
        "one two three", line_length=5, line_count=2
    )
    assert wrapped == ("one ", "two ")
    assert "SAP text exceeds the 2-line limit; omitting 1 wrapped lines." in caplog.text

    caplog.clear()
    wrapped = invoice_context._wrap_sap_text("abcdefghij", line_length=5, line_count=2)
    assert wrapped == ("abcde", "fghij")
    assert "abcdefghij" == "".join(wrapped)
    assert not caplog.text

    caplog.clear()
    wrapped = invoice_context._wrap_sap_text("abcdefghijk", line_length=5, line_count=2)
    assert wrapped == ("abcde", "fghij")
    assert "abcdefghijk" != "".join(wrapped)
    assert "SAP text exceeds the 2-line limit; omitting 1 wrapped lines." in caplog.text


@pytest.fixture
def invoice(db, settings) -> Invoice:
    settings.SAP_LANDUSE_VALUES = {
        "sender_id": "ID990",
        "sales_org": "9999",
        "sales_office": "9000",
        "distribution_channel": "90",
        "division": "90",
        "pmntterm": "Z900",
    }
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    recipient = AgreementParty.objects.create(
        agreement=agreement,
        name="Example & Sons",
        business_id="1234567-8",
        street_address="Main street 1",
        postal_code="00100",
        city="Helsinki",
    )
    BillingDetails.objects.create(
        agreement_party=recipient,
        ovt_code="003712345678",
        sap_customer_number="1000123",
        customer_reference="Customer reference",
    )
    return Invoice.objects.create(
        agreement=agreement,
        recipient_party=recipient,
        installment_sequence_number=1,
        due_date=date(2026, 10, 31),
        invoice_type=InvoiceType.LAND_USE_COMPENSATION,
    )


def _seed_invoice(invoice: Invoice, **values):
    # Seed historical states that normal lifecycle operations cannot create.
    models.QuerySet.update(Invoice.objects.filter(pk=invoice.pk), **values)
    invoice.refresh_from_db()


def _seed_item(**values):
    # XML rendering tests construct varied historical invoice fixtures.
    item = InvoiceItem(**values)
    models.QuerySet.bulk_create(InvoiceItem.objects.all(), [item])
    return item


@pytest.mark.django_db
@pytest.mark.parametrize("has_installment", [False, True])
def test_invoice_xml_contract_number(invoice: Invoice, has_installment):
    if has_installment:
        contract = Contract.objects.create(
            agreement=invoice.agreement, contract_number="ED12345"
        )
        schedule = PaymentSchedule.objects.create(
            agreement=invoice.agreement,
            recipient_party=invoice.recipient_party,
            contract=contract,
        )
        installment = PaymentScheduleInstallment.objects.create(
            payment_schedule=schedule,
            installment_sequence_number=1,
            due_date=invoice.due_date,
        )
        _seed_invoice(invoice, source_payment_schedule_installment=installment)

    root = ElementTree.fromstring(render_single_invoice_xml(invoice))
    assert root.findtext("SBO_SalesOrder/ContractNumber") == (
        "ED12345" if has_installment else ""
    )
    expected_bill_text = ["Maankäyttösopimus: MA123-1"]
    expected_bill_text.extend([""] * (6 - len(expected_bill_text)))
    assert [
        root.findtext(f"SBO_SalesOrder/BillTextL{number}") for number in range(1, 7)
    ] == expected_bill_text


@pytest.mark.django_db
def test_invoice_bill_text_includes_agreement_and_preparer_details(
    invoice: Invoice, django_user_model
):
    invoice.agreement.detailed_plan = DetailedPlan.objects.create(plan_number="12345")
    invoice.agreement.save()
    contract = Contract.objects.create(
        agreement=invoice.agreement, contract_number="ED12345"
    )
    schedule = PaymentSchedule.objects.create(
        agreement=invoice.agreement,
        recipient_party=invoice.recipient_party,
        contract=contract,
    )
    installment = PaymentScheduleInstallment.objects.create(
        payment_schedule=schedule,
        installment_sequence_number=1,
        due_date=invoice.due_date,
    )
    for username, first_name, last_name, email in (
        ("first", "Anna", "Example", "anna@example.com"),
        ("second", "Matti", "Meikäläinen", "matti@example.com"),
    ):
        user = django_user_model.objects.create(
            username=username, first_name=first_name, last_name=last_name, email=email
        )
        AgreementPreparer.objects.create(agreement=invoice.agreement, preparer=user)

    invoice = Invoice.objects.create(
        agreement=invoice.agreement,
        recipient_party=invoice.recipient_party,
        source_payment_schedule_installment=installment,
        installment_sequence_number=1,
        due_date=invoice.due_date,
        invoice_type=invoice.invoice_type,
    )
    expected = (
        "Maankäyttösopimus: MA123-1\n"
        "Asemakaava: 12345\n"
        "Lisätiedot: Anna Example, anna@example.com\n"
        "Lisätiedot: Matti Meikäläinen, matti@example.com"
    )
    assert invoice.bill_text == expected
    invoice.agreement.preparers.all().delete()
    invoice.agreement.detailed_plan.plan_number = "changed"
    invoice.agreement.detailed_plan.save()
    invoice.refresh_from_db()
    assert invoice.bill_text == expected
    root = ElementTree.fromstring(render_single_invoice_xml(invoice))
    assert [
        root.findtext(f"SBO_SalesOrder/BillTextL{number}") for number in range(1, 7)
    ] == [
        "Maankäyttösopimus: MA123-1",
        "Asemakaava: 12345",
        "Lisätiedot: Anna Example, anna@example.com",
        "Lisätiedot: Matti Meikäläinen, matti@example.com",
        "",
        "",
    ]


@pytest.mark.django_db
def test_invoice_bill_text_wraps_and_warns_on_overflow(
    invoice: Invoice, django_user_model, caplog
):
    user = django_user_model.objects.create(
        username="long", first_name="X" * 150, last_name="Y" * 150, email="z" * 100
    )
    AgreementPreparer.objects.create(agreement=invoice.agreement, preparer=user)

    invoice = Invoice.objects.create(
        agreement=invoice.agreement,
        recipient_party=invoice.recipient_party,
        installment_sequence_number=1,
        due_date=invoice.due_date,
        invoice_type=invoice.invoice_type,
    )
    root = ElementTree.fromstring(render_single_invoice_xml(invoice))
    lines = [
        root.findtext(f"SBO_SalesOrder/BillTextL{number}") for number in range(1, 7)
    ]
    assert lines[0] == "Maankäyttösopimus: MA123-1"
    assert all(line is not None and len(line) <= 70 for line in lines)
    assert invoice.bill_text.split("\n") == lines
    assert "SAP bill text exceeds the 6-line limit" in caplog.text


@pytest.mark.django_db
@patch("laske_export.landuse_export.send_invoices_xml")
def test_invoice_xml_is_saved_before_and_preserved_when_sent(
    send_invoices_xml, invoice: Invoice, monkeypatch
):
    assert invoice.sap_xml is None

    monkeypatch.setattr(timezone, "localdate", lambda: invoice.due_date)

    _seed_invoice(
        invoice, status=InvoiceStatus.WAITING_TO_BE_SENT, due_date=timezone.localdate()
    )

    invoice.save_sap_xml()
    original_xml = invoice.sap_xml

    call_command("send_landuse_invoices")
    invoice.refresh_from_db()
    assert invoice.sap_xml == original_xml

    root = ElementTree.fromstring(invoice.sap_xml or "")
    sales_order = root

    beginning_of_due_date_month = date(invoice.due_date.year, invoice.due_date.month, 1)

    assert root.tag == "SBO_SalesOrder"
    assert sales_order.findtext("SenderId") == "ID990"
    assert sales_order.findtext("Reference") == str(invoice.invoice_identifier)
    assert sales_order.findtext("OrderType") == "ZTY1"
    assert sales_order.findtext("BillingDate") == beginning_of_due_date_month.strftime(
        "%Y%m%d"
    )
    assert sales_order.findtext("OrderParty/PriorityName1") == "Example & Sons"
    assert sales_order.findtext("OrderParty/SAPCustomerID") == "1000123"
    assert sales_order.findtext("BillingParty1/CustomerOVT") == "003712345678"
    assert invoice.sent_at is not None
    assert invoice.status == InvoiceStatus.OPEN
    export_log = LanduseInvoiceExportLog.objects.get()
    assert invoice.sap_xml in export_log.exported_xml
    send_invoices_xml.assert_called_once_with(export_log.pk, export_log.exported_xml)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "description",
    [
        "Land-use compensation",
        'Compensation & interest <2026> "quoted"',
        "Korvaus \u00e4\u00f6\u00e5",
        "A" * 41,
    ],
)
def test_invoice_generation_creates_valid_xml(invoice: Invoice, description):
    _seed_item(
        invoice=invoice,
        item_type=InvoiceItemType.LAND_USE_COMPENSATION,
        description=description,
        line_text="Maankäyttökorvaus, erä 1/1",
        amount=Decimal("1250.50"),
    )

    xml = render_single_invoice_xml(invoice)

    # Would raise ElementTree.ParseError if not valid XML
    root = ElementTree.fromstring(xml.encode("utf-8"))

    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert root.tag == "SBO_SalesOrderContainer"
    assert len(root) == 1
    sales_order = root[0]
    assert sales_order.tag == "SBO_SalesOrder"
    assert sales_order.findtext("Reference") == str(invoice.invoice_identifier)
    assert sales_order.findtext("OrderParty/PriorityName1") == "Example & Sons"
    assert len(sales_order.findall("LineItem")) == 1
    assert sales_order.findtext("LineItem/LineTextL1") == "Maankäyttökorvaus, erä 1/1"
    assert all(
        sales_order.findtext(f"LineItem/LineTextL{number}") == ""
        for number in range(2, 7)
    )
    assert sales_order.findtext("LineItem/Quantity") == "1,00"
    assert sales_order.findtext("LineItem/NetPrice") == "1250,50"
    assert sales_order.findtext("LineItem/Material") == "20002010"
    assert sales_order.findtext("LineItem/MaterialDescription") == description[:40]
    assert sales_order.findtext("LineItem/WBS_Element") == "2810K00281300005"


@pytest.mark.django_db
def test_invoice_line_items_include_order_material_fields(invoice: Invoice):
    for description in ("First item", "Second item"):
        _seed_item(
            invoice=invoice,
            item_type=InvoiceItemType.LAND_USE_COMPENSATION,
            description=description,
            line_text="Maankäyttökorvaus, erä 1/1",
            amount=Decimal("1.00"),
        )

    xml = render_single_invoice_xml(invoice)
    line_items = ElementTree.fromstring(xml).findall("SBO_SalesOrder/LineItem")

    assert len(line_items) == 2
    for line_item, description in zip(line_items, ("First item", "Second item")):
        assert line_item.findtext("Material") == "20002010"
        assert line_item.findtext("MaterialDescription") == description
        assert line_item.findtext("LineTextL1") == "Maankäyttökorvaus, erä 1/1"
        assert all(
            line_item.findtext(f"LineTextL{number}") == "" for number in range(2, 7)
        )
        assert line_item.findtext("WBS_Element") == "2810K00281300005"


@pytest.mark.django_db
def test_party_name_is_wrapped_into_priority_and_info_name_lines(invoice: Invoice):
    long_name = "A" * 120
    snapshot = invoice.recipient_snapshot
    models.QuerySet.update(
        type(snapshot).objects.filter(pk=snapshot.pk), name=long_name
    )
    snapshot.refresh_from_db()

    xml = render_single_invoice_xml(invoice)
    sales_order = ElementTree.fromstring(xml).find("SBO_SalesOrder")
    expected_lines = [long_name[index : index + 35] for index in range(0, 120, 35)]

    for party_name in ("OrderParty", "BillingParty1"):
        priority_names = [
            sales_order.findtext(f"{party_name}/PriorityName{number}")
            for number in range(1, 5)
        ]
        info_names = [
            sales_order.findtext(f"{party_name}/InfoName{number}")
            for number in range(1, 5)
        ]
        assert priority_names == expected_lines
        assert info_names == expected_lines


@pytest.mark.django_db
def test_party_address_is_wrapped_into_priority_and_info_address_lines(
    invoice: Invoice,
):
    address = "A" * 60
    snapshot = invoice.recipient_snapshot
    models.QuerySet.update(
        type(snapshot).objects.filter(pk=snapshot.pk), street_address=address
    )
    snapshot.refresh_from_db()

    xml = render_single_invoice_xml(invoice)
    sales_order = ElementTree.fromstring(xml).find("SBO_SalesOrder")
    expected_lines = [address[:35], address[35:]]

    for party_name in ("OrderParty", "BillingParty1"):
        priority_addresses = [
            sales_order.findtext(f"{party_name}/PriorityAddress{number}")
            for number in range(1, 3)
        ]
        info_addresses = [
            sales_order.findtext(f"{party_name}/InfoAddress{number}")
            for number in range(1, 3)
        ]
        assert priority_addresses == expected_lines
        assert info_addresses == expected_lines


@pytest.mark.django_db
def test_invoice_linetext_is_independent_of_long_material_description(
    invoice: Invoice, caplog
):
    description = "x" * 50
    _seed_item(
        invoice=invoice,
        item_type=InvoiceItemType.LAND_USE_COMPENSATION,
        description=description,
        line_text="Maankäyttökorvaus, erä 1/1",
        amount=Decimal("1250.50"),
    )

    xml = render_single_invoice_xml(invoice)
    line_item = ElementTree.fromstring(xml).find("SBO_SalesOrder/LineItem")
    linetext_elements = [
        element for element in line_item if element.tag.startswith("LineTextL")
    ]

    assert [element.tag for element in linetext_elements] == [
        f"LineTextL{number}" for number in range(1, 7)
    ]
    assert linetext_elements[0].text == "Maankäyttökorvaus, erä 1/1"
    assert all(element.text is None for element in linetext_elements[1:])
    assert line_item.findtext("MaterialDescription") == description[:40]
    assert (
        "Truncated SAP field SapLineItemContext.material_description from 50 to 40 characters; "
        "10 characters discarded."
    ) in caplog.text


@pytest.mark.django_db
def test_render_single_invoice_xml_does_not_save(invoice: Invoice):
    _seed_item(
        invoice=invoice,
        item_type=InvoiceItemType.LAND_USE_COMPENSATION,
        description="Preview item",
        amount=Decimal("1250.50"),
    )

    preview_xml = render_single_invoice_xml(invoice)

    assert (
        ElementTree.fromstring(preview_xml).findtext(
            "SBO_SalesOrder/LineItem/MaterialDescription"
        )
        == "Preview item"
    )
    invoice.refresh_from_db()
    assert invoice.sap_xml is None
    assert invoice.sent_at is None


@pytest.mark.django_db
def test_render_single_invoice_xml_truncates_overlong_fields_with_warning(
    invoice: Invoice, settings, caplog
):
    settings.SAP_LANDUSE_VALUES["sender_id"] = "TOO-LONG"

    xml = render_single_invoice_xml(invoice)

    assert ElementTree.fromstring(xml).findtext("SBO_SalesOrder/SenderId") == "TOO-L"
    assert "Truncated SAP field SapSalesOrderContext.sender_id" in caplog.text
    assert "3 characters discarded" in caplog.text


@pytest.mark.django_db
@patch("laske_export.landuse_export.send_invoices_xml")
def test_xml_is_immutable_after_invoice_is_sent(
    send_invoices_xml, invoice: Invoice, monkeypatch
):
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)
    _seed_item(
        invoice=invoice,
        item_type=InvoiceItemType.LAND_USE_COMPENSATION,
        description="Original item",
        amount=Decimal("1250.50"),
    )
    _seed_invoice(
        invoice, status=InvoiceStatus.WAITING_TO_BE_SENT, due_date=timezone.localdate()
    )
    invoice.save_sap_xml()
    call_command("send_landuse_invoices")
    invoice.refresh_from_db()
    original_xml = invoice.sap_xml

    with pytest.raises(ValidationError, match="cannot be updated"):
        invoice.due_date = date(2026, 12, 31)
        invoice.save()
    with pytest.raises(ValidationError, match="cannot be changed"):
        InvoiceItem.objects.create(
            invoice=invoice,
            item_type=InvoiceItemType.INTEREST,
            description="Late item",
            amount=Decimal("1.00"),
        )
    call_command("send_landuse_invoices")
    send_invoices_xml.assert_called_once()

    invoice.refresh_from_db()
    assert invoice.sap_xml == original_xml


@pytest.mark.django_db
def test_manual_invoice_identifier_is_rejected_on_creation(invoice: Invoice):
    with pytest.raises(ValidationError, match="generated automatically"):
        Invoice.objects.create(
            agreement=invoice.agreement,
            recipient_party=invoice.recipient_party,
            installment_sequence_number=1,
            invoice_identifier=1_000_000_020,
        )


@pytest.mark.django_db
def test_invoice_identifier_cannot_be_changed(invoice: Invoice):
    original_identifier = invoice.invoice_identifier
    invoice.invoice_identifier += 1

    with pytest.raises(ValidationError, match="cannot be updated"):
        invoice.save()

    invoice.refresh_from_db()
    assert invoice.invoice_identifier == original_identifier


@pytest.mark.django_db
def test_render_multiple_invoices(invoice: Invoice):
    root = ElementTree.fromstring(render_invoices_xml([invoice, invoice]))

    assert root.tag == "SBO_SalesOrderContainer"
    assert len(root.findall("SBO_SalesOrder")) == 2


@pytest.mark.django_db
@pytest.mark.parametrize("has_eligible_invoice", [False, True])
@patch("laske_export.landuse_export.send_invoices_xml")
def test_send_landuse_invoices_logs_progress(
    send_invoices_xml, invoice, has_eligible_invoice, caplog, monkeypatch
):
    caplog.set_level(logging.INFO, logger="laske_export.landuse_export")

    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)

    _seed_invoice(
        invoice,
        due_date=timezone.localdate(),
        status=(
            InvoiceStatus.WAITING_TO_BE_SENT
            if has_eligible_invoice
            else InvoiceStatus.DRAFT
        ),
    )
    if has_eligible_invoice:
        invoice.save_sap_xml()

    call_command("send_landuse_invoices")

    assert "Finding unsent land-use invoices with due dates on or before" in caplog.text
    assert f"Found {int(has_eligible_invoice)} land-use invoices to send" in caplog.text
    if has_eligible_invoice:
        assert "Sending 1 land-use invoices to SAP" in caplog.text
        assert "Sent 1 land-use invoices to SAP." in caplog.text
        send_invoices_xml.assert_called_once()
    else:
        assert "No land-use invoices to send." in caplog.text
        send_invoices_xml.assert_not_called()

    export_log = LanduseInvoiceExportLog.objects.get()
    assert export_log.succeeded is True
    assert export_log.ended_at >= export_log.started_at
    assert export_log.error == ""
    assert export_log.invoice_ids == ([invoice.pk] if has_eligible_invoice else [])
    if not has_eligible_invoice:
        assert export_log.exported_filename == ""
        assert export_log.exported_xml == ""


@pytest.mark.django_db
@patch(
    "laske_export.landuse.invoice_context._sales_order_context",
    wraps=invoice_context._sales_order_context,
)
@patch("laske_export.landuse_export.send_invoices_xml")
def test_send_landuse_invoices_batches_due_invoices(
    send_invoices_xml, sales_order_context, invoice, monkeypatch
):
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)
    today = FIXED_TODAY
    _seed_invoice(
        invoice,
        due_date=today + relativedelta(months=1),
        status=InvoiceStatus.WAITING_TO_BE_SENT,
    )

    overdue_to_be_sent = Invoice.objects.create(
        agreement=invoice.agreement,
        recipient_party=invoice.recipient_party,
        installment_sequence_number=2,
        due_date=today - relativedelta(days=1),
        invoice_type=InvoiceType.LAND_USE_COMPENSATION,
        status=InvoiceStatus.WAITING_TO_BE_SENT,
    )
    invoice.save_sap_xml()
    overdue_to_be_sent.save_sap_xml()

    call_command("send_landuse_invoices")

    send_invoices_xml.assert_called_once()
    batch_id, xml = send_invoices_xml.call_args.args
    export_log = LanduseInvoiceExportLog.objects.get()
    assert batch_id == export_log.pk

    orders = ElementTree.fromstring(xml).findall("SBO_SalesOrder")
    assert [order.findtext("Reference") for order in orders] == [
        str(invoice.invoice_identifier),
        str(overdue_to_be_sent.invoice_identifier),
    ]
    assert export_log.invoice_ids == [invoice.pk, overdue_to_be_sent.pk]
    assert LanduseInvoiceExportLog.objects.filter(
        invoice_ids__contains=[overdue_to_be_sent.pk]
    ).exists()
    assert export_log.succeeded is True
    assert export_log.exported_filename == (
        f"MTIL_IN_ID990_9999_LANDUSE_{export_log.pk:08}.xml"
    )
    assert export_log.exported_xml == xml
    assert export_log.ended_at >= export_log.started_at

    for sent_invoice in (invoice, overdue_to_be_sent):
        sent_invoice.refresh_from_db()
        assert sent_invoice.sent_at is not None
        assert sent_invoice.status == InvoiceStatus.OPEN
        assert ElementTree.fromstring(sent_invoice.sap_xml).tag == "SBO_SalesOrder"
        assert sent_invoice.sap_xml in xml

    call_command("send_landuse_invoices")
    send_invoices_xml.assert_called_once()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "excluded", ["future", "sent", "draft", "open", "paid", "credited"]
)
@patch("laske_export.landuse_export.send_invoices_xml")
def test_send_landuse_invoices_excludes_ineligible_invoices(
    send_invoices_xml, invoice, excluded, monkeypatch
):
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)
    monkeypatch.setattr(
        timezone,
        "now",
        lambda: timezone.make_aware(datetime(2026, 1, 31)),
    )

    values = {
        "due_date": timezone.localdate(),
        "status": InvoiceStatus.WAITING_TO_BE_SENT,
    }

    if excluded == "future":
        values["due_date"] += relativedelta(months=1, days=1)
    elif excluded == "sent":
        values["sent_at"] = timezone.now()
    else:
        values["status"] = excluded
    _seed_invoice(invoice, **values)

    call_command("send_landuse_invoices")

    send_invoices_xml.assert_not_called()
    invoice.refresh_from_db()
    assert invoice.sap_xml is None


@pytest.mark.django_db
@patch(
    "laske_export.landuse_export.send_invoices_xml",
    side_effect=OSError("Upload failed"),
)
def test_send_landuse_invoices_keeps_invoices_unsent_on_failure(
    send_invoices_xml, invoice, monkeypatch, caplog
):
    import logging

    from laske_export import landuse_export

    caplog.set_level(logging.INFO, logger="laske_export.landuse_export")
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)

    def raise_about_missing_remote_file(export_id: int) -> None:
        raise FileNotFoundError("missing file")

    monkeypatch.setattr(
        landuse_export,
        "delete_invoices_xml_from_remote",
        raise_about_missing_remote_file,
    )
    _seed_invoice(
        invoice, due_date=timezone.localdate(), status=InvoiceStatus.WAITING_TO_BE_SENT
    )
    invoice.save_sap_xml()
    original_xml = invoice.sap_xml

    with pytest.raises(OSError, match="Upload failed"):
        call_command("send_landuse_invoices")

    invoice.refresh_from_db()
    assert invoice.sent_at is None
    assert invoice.sap_xml == original_xml
    assert invoice.status == InvoiceStatus.WAITING_TO_BE_SENT

    export_log = LanduseInvoiceExportLog.objects.get()
    assert export_log.succeeded is False
    assert export_log.error == "Upload failed"
    assert export_log.invoice_ids == [invoice.pk]
    assert export_log.exported_filename.endswith(f"LANDUSE_{export_log.pk:08}.xml")
    assert export_log.exported_xml == send_invoices_xml.call_args.args[1]
    assert export_log.ended_at >= export_log.started_at
    assert "Likely the file was not uploaded at all" in caplog.text


@pytest.mark.django_db
@patch("laske_export.landuse_export.send_invoices_xml")
@patch("laske_export.landuse_export.delete_invoices_xml_from_remote")
def test_uploaded_batch_is_removed_when_database_update_fails(
    delete_invoices_xml_from_remote, send_invoices_xml, invoice, monkeypatch
):
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)

    _seed_invoice(
        invoice, due_date=FIXED_TODAY, status=InvoiceStatus.WAITING_TO_BE_SENT
    )
    invoice.save_sap_xml()

    def fail_transition(*args, **kwargs):
        raise RuntimeError("DB update failed")

    monkeypatch.setattr(
        Invoice,
        "mark_exported",
        fail_transition,
    )
    with pytest.raises(RuntimeError, match="DB update failed"):
        call_command("send_landuse_invoices")

    export_log = LanduseInvoiceExportLog.objects.get()
    invoice.refresh_from_db()
    assert invoice.sent_at is None
    send_invoices_xml.assert_called_once()
    delete_invoices_xml_from_remote.assert_called_once_with(export_log.pk)


@pytest.mark.django_db
@patch("laske_export.landuse_export.send_invoices_xml")
def test_send_landuse_invoices_logs_missing_snapshot(
    send_invoices_xml, invoice, monkeypatch
):
    monkeypatch.setattr(timezone, "localdate", lambda: FIXED_TODAY)

    _seed_invoice(
        invoice, due_date=FIXED_TODAY, status=InvoiceStatus.WAITING_TO_BE_SENT
    )

    with pytest.raises(ValidationError, match="has no saved SAP XML"):
        call_command("send_landuse_invoices")

    export_log = LanduseInvoiceExportLog.objects.get()
    assert export_log.succeeded is False
    assert "has no saved SAP XML" in export_log.error
    assert export_log.exported_xml == ""
    assert export_log.invoice_ids == [invoice.pk]
    assert export_log.ended_at >= export_log.started_at
    send_invoices_xml.assert_not_called()
    invoice.refresh_from_db()
    assert invoice.sent_at is None
    assert invoice.status == InvoiceStatus.WAITING_TO_BE_SENT
