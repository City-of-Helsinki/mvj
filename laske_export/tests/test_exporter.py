import datetime
import json
import logging
import os
import tempfile
import xml.etree.ElementTree as et  # noqa
from decimal import Decimal
from glob import glob
from typing import Callable

import pytest
from django.conf import settings
from django.core import mail
from django.test import override_settings

from laske_export.enums import LaskeExportLogInvoiceStatus
from laske_export.exporter import LaskeExporter
from laske_export.models import LaskeExportLog
from laske_export.utils import calculate_payment_reference_checksum
from leasing.enums import ServiceUnitId, TenantContactType
from leasing.models.contact import Contact, ContactType
from leasing.models.invoice import Invoice, InvoiceRow
from leasing.models.lease import Lease
from leasing.models.receivable_type import ReceivableType
from leasing.models.service_unit import ServiceUnit
from leasing.models.tenant import Tenant, TenantContact

from .conftest import (
    get_exported_file_as_tree,
    laske_exporter_send_with_error__error_message,
)


@pytest.fixture
def billing_period() -> tuple[datetime.date, datetime.date]:
    billing_period_start_date = datetime.date(year=2017, month=7, day=1)
    billing_period_end_date = datetime.date(year=2017, month=12, day=31)
    return billing_period_start_date, billing_period_end_date


@pytest.fixture
def lease(lease_factory: Callable[..., Lease]) -> Lease:
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=5, notice_period_id=1
    )
    return lease


@pytest.fixture
def invoice(
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    lease,
    billing_period,
):
    billing_period_start_date, billing_period_end_date = billing_period

    contact = contact_factory(
        name="Company",
        type=ContactType.BUSINESS,
        business_id="1234567-8",
    )

    invoice = invoice_factory(
        lease=lease,
        total_amount=Decimal("123.45"),
        billed_amount=Decimal("123.45"),
        outstanding_amount=Decimal("123.45"),
        recipient=contact,
        billing_period_start_date=billing_period_start_date,
        billing_period_end_date=billing_period_end_date,
    )

    return invoice


@pytest.fixture
def broken_invoice(
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    lease,
    billing_period,
):
    billing_period_start_date, billing_period_end_date = billing_period

    broken_contact = contact_factory(
        name="Broken Company",
        type=ContactType.BUSINESS,
        business_id="1234567-89",  # Incorrect business id
    )

    broken_invoice = invoice_factory(
        lease=lease,
        total_amount=Decimal("123.45"),
        billed_amount=Decimal("123.45"),
        outstanding_amount=Decimal("123.45"),
        recipient=broken_contact,
        billing_period_start_date=billing_period_start_date,
        billing_period_end_date=billing_period_end_date,
    )

    return broken_invoice


@pytest.mark.django_db
def test_invalid_export_invoice(
    broken_invoice,
    invoice,
    monkeypatch_laske_exporter_send,
    mock_sftp,
):
    exporter = LaskeExporter(service_unit=invoice.service_unit)
    exporter.export_invoices([broken_invoice, invoice])

    logs = LaskeExportLog.objects.all()
    assert logs.count() == 1

    log = logs[0]
    assert log.invoices.count() == 2

    log_items = log.laskeexportloginvoiceitem_set.all()
    assert log_items.count() == 2

    failed_invoice_logs = log_items.filter(status=LaskeExportLogInvoiceStatus.FAILED)
    assert failed_invoice_logs.count() == 1
    failed_invoice_log = failed_invoice_logs[0]
    assert failed_invoice_log.status == LaskeExportLogInvoiceStatus.FAILED
    error_json = json.loads(failed_invoice_log.information)
    assert "customer_yid" in error_json

    sent_invoice_logs = log_items.filter(status=LaskeExportLogInvoiceStatus.SENT)
    assert sent_invoice_logs.count() == 1


@pytest.mark.django_db
@override_settings(FLAG_REUSABLE_PAYMENT_REFERENCES=True)
def test_export_invalid_invoice_not_marked_sent(
    service_unit_factory: Callable[..., ServiceUnit],
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    lease_factory: Callable[..., Lease],
    monkeypatch_laske_exporter_send,
    caplog: pytest.LogCaptureFixture,
    mock_sftp,
):
    service_unit = service_unit_factory()
    valid_invoice: Invoice = invoice_factory(
        service_unit=service_unit,
        lease=lease_factory(),
        total_amount=1,
        billed_amount=1,
    )
    contact_with_invalid_electronic_billing_address = contact_factory(
        electronic_billing_address="x" * 100
    )
    invalid_invoice: Invoice = invoice_factory(
        service_unit=service_unit,
        lease=lease_factory(),
        total_amount=2,
        billed_amount=2,
        # Has too long `electronic_billing_address` which is expected to fail sales_order.validate()
        recipient=contact_with_invalid_electronic_billing_address,
    )
    exporter = LaskeExporter(service_unit=service_unit)
    caplog.set_level(logging.ERROR)  # set log level for captured log messages
    exporter.export_invoices([valid_invoice, invalid_invoice])
    valid_invoice.refresh_from_db()
    assert valid_invoice.sent_to_sap_at is not None
    base_reference = (
        f"000{str(valid_invoice.recipient_id).zfill(10)}"
        f"{str(valid_invoice.lease_id).zfill(10)}"
    )
    assert valid_invoice.payment_reference == (
        base_reference + calculate_payment_reference_checksum(base_reference)
    )
    invalid_invoice.refresh_from_db()
    assert invalid_invoice.sent_to_sap_at is None
    assert invalid_invoice.payment_reference == ""
    assert len(caplog.messages) == 1
    assert str(invalid_invoice.id) in caplog.messages[0]


@pytest.mark.django_db
@pytest.mark.parametrize("enabled", [False, True])
def test_payment_reference_survives_flag_change(
    enabled, settings, tmp_path, invoice, monkeypatch_laske_exporter_send, mock_sftp
):
    settings.LASKE_EXPORT_ROOT = str(tmp_path)
    settings.FLAG_REUSABLE_PAYMENT_REFERENCES = enabled
    exporter = LaskeExporter(service_unit=invoice.service_unit)

    first_log = exporter.export_invoices([invoice])
    invoice.refresh_from_db()
    if enabled:
        base_reference = (
            f"288{str(invoice.recipient_id).zfill(10)}"
            f"{str(invoice.lease_id).zfill(10)}"
        )
    else:
        base_reference = f"288{invoice.number}"
    expected = base_reference + calculate_payment_reference_checksum(base_reference)
    assert invoice.payment_reference == expected
    assert (
        et.parse(tmp_path / first_log.filename).findtext(
            "./SBO_SalesOrder/PaymentReference"
        )
        == expected
    )

    settings.FLAG_REUSABLE_PAYMENT_REFERENCES = not enabled
    second_log = exporter.export_invoices([invoice])
    invoice.refresh_from_db()
    assert invoice.payment_reference == expected
    assert (
        et.parse(tmp_path / second_log.filename).findtext(
            "./SBO_SalesOrder/PaymentReference"
        )
        == expected
    )


@pytest.mark.django_db
def test_send_invoices_to_laske_command_handle(
    broken_invoice, send_invoices_to_laske_command_handle, mock_sftp
):
    broken_invoice.refresh_from_db()

    assert len(mail.outbox) == 1

    export_mail = mail.outbox[0]
    assert "Failed" in export_mail.body
    assert (
        "#{} ({})".format(broken_invoice.number, broken_invoice.lease.identifier)
        in export_mail.body
    )


@pytest.mark.django_db
def test_send_invoices_to_laske_command_handle_with_unexpected_error(
    send_invoices_to_laske_command_handle_with_unexpected_error,
):
    assert len(mail.outbox) == 1

    export_mail = mail.outbox[0]
    assert "X-Priority" in export_mail.extra_headers
    assert export_mail.extra_headers["X-Priority"] == "1"  # High
    assert laske_exporter_send_with_error__error_message in export_mail.body


@pytest.mark.django_db
@override_settings(LASKE_EXPORT_ANNOUNCE_EMAIL=None)
@pytest.mark.parametrize("service_unit_to_use", [0, 1])
def test_send_invoices_service_unit(
    settings,
    tmp_path,
    service_unit_factory: Callable[..., ServiceUnit],
    receivable_type_factory: Callable[..., ReceivableType],
    lease_factory: Callable[..., Lease],
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    send_invoices_to_laske_command,
    monkeypatch_laske_exporter_send,
    service_unit_to_use: int,
    mock_sftp,
):
    settings.LASKE_EXPORT_ROOT = str(tmp_path)

    service_units = []
    for i in range(1, 3):
        service_unit = service_unit_factory(
            invoice_number_sequence_name=f"test_sequence{i}",
            first_invoice_number=1 if i == 1 else 500,
            laske_sender_id=f"TEST{i}",
            laske_sales_org=f"ORG{i}",
        )
        service_unit.default_receivable_type_rent = receivable_type_factory(
            name="Maanvuokraus", service_unit=service_unit
        )
        service_unit.default_receivable_type_collateral = receivable_type_factory(
            name="Rahavakuus", service_unit=service_unit
        )
        service_unit.save()
        service_units.append(service_unit)

    leases = [
        lease_factory(
            type_id=1,
            municipality_id=1,
            district_id=5,
            notice_period_id=1,
            service_unit=service_units[0],
        ),
        lease_factory(
            type_id=1,
            municipality_id=1,
            district_id=5,
            notice_period_id=1,
            service_unit=service_units[1],
        ),
    ]

    contacts = [
        contact_factory(
            first_name="First name", last_name="Last name", type=ContactType.PERSON
        ),
        contact_factory(
            first_name="First name2", last_name="Last name2", type=ContactType.PERSON
        ),
    ]

    invoices = [
        invoice_factory(
            lease=leases[0],
            total_amount=Decimal("123.45"),
            billed_amount=Decimal("123.45"),
            outstanding_amount=Decimal("123.45"),
            recipient=contacts[0],
            service_unit=service_units[0],
        ),
        invoice_factory(
            lease=leases[1],
            total_amount=Decimal("123.45"),
            billed_amount=Decimal("123.45"),
            outstanding_amount=Decimal("123.45"),
            recipient=contacts[1],
            service_unit=service_units[1],
        ),
    ]

    service_unit = service_units[service_unit_to_use]

    command = send_invoices_to_laske_command
    command.handle(service_unit_id=service_unit.id)

    invoice = invoices[service_unit_to_use]
    invoice.refresh_from_db()

    assert invoice.number == service_unit.first_invoice_number

    other_invoice = invoices[0 if service_unit_to_use == 1 else 1]
    other_invoice.refresh_from_db()

    # Check that the invoice in the other service unit has not been handled
    assert other_invoice.number is None
    assert other_invoice.sent_to_sap_at is None

    # Find the exported xml file and check that there is only one file
    files = glob(settings.LASKE_EXPORT_ROOT + "/MTIL_IN_*.xml")
    assert len(files) == 1
    exported_file = files[0]

    # Check that the file name has the sender ID in it
    assert service_unit.laske_sender_id in exported_file

    # Check that the XML has the correct values from the service unit
    xml_tree = et.parse(exported_file)
    assert len(xml_tree.findall("./SBO_SalesOrder")) == 1
    assert (
        xml_tree.find("./SBO_SalesOrder/SalesOrg").text == service_unit.laske_sales_org
    )
    assert xml_tree.find("./SBO_SalesOrder/Reference").text == str(invoice.number)


@pytest.fixture
def _order_number_test_setup(
    settings,
    tmp_path,
    service_unit_factory: Callable[..., ServiceUnit],
    receivable_type_factory: Callable[..., ReceivableType],
    lease_factory: Callable[..., Lease],
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    invoice_row_factory: Callable[..., InvoiceRow],
    monkeypatch_laske_exporter_send,
):
    settings.LASKE_EXPORT_ROOT = str(tmp_path)

    test_data = {}
    test_data["service_unit"] = service_unit_factory(
        name="Test service unit",
        laske_sender_id="TEST1",
        laske_sales_org="ORG1",
    )

    receivable_type_rent = receivable_type_factory(
        name="Maanvuokraus", service_unit=test_data["service_unit"]
    )
    receivable_type_collateral = receivable_type_factory(
        name="Rahavakuus", service_unit=test_data["service_unit"]
    )
    test_data["service_unit"].default_receivable_type_rent = receivable_type_rent
    test_data["service_unit"].default_receivable_type_collateral = (
        receivable_type_collateral
    )
    test_data["service_unit"].save()

    test_data["lease"] = lease_factory(
        type_id=1,
        municipality_id=1,
        district_id=5,
        notice_period_id=1,
        service_unit=test_data["service_unit"],
    )

    contact = contact_factory(
        first_name="First name",
        last_name="Last name",
        type=ContactType.PERSON,
        service_unit=test_data["service_unit"],
    )

    test_data["invoice"] = invoice_factory(
        lease=test_data["lease"],
        total_amount=Decimal("123.45"),
        billed_amount=Decimal("123.45"),
        outstanding_amount=Decimal("123.45"),
        recipient=contact,
        service_unit=test_data["service_unit"],
    )

    invoice_row_factory(
        invoice=test_data["invoice"],
        receivable_type=receivable_type_rent,
        amount=Decimal("123.45"),
    )

    return test_data


@pytest.mark.django_db
@override_settings(LASKE_EXPORT_ANNOUNCE_EMAIL=None)
def test_send_invoices_order_num_from_lease_type(
    settings,
    _order_number_test_setup,
    send_invoices_to_laske_command,
    monkeypatch_laske_exporter_send,
    mock_sftp,
):
    send_invoices_to_laske_command.handle(
        service_unit_id=_order_number_test_setup["service_unit"].id
    )

    xml_tree = get_exported_file_as_tree(settings)
    line_item = xml_tree.find("./SBO_SalesOrder/LineItem")

    assert (
        line_item.find("Material").text
        == _order_number_test_setup["lease"].type.sap_material_code
    )
    assert (
        line_item.find("WBS_Element").text
        == _order_number_test_setup["lease"].type.sap_project_number
    )


@pytest.mark.django_db
@override_settings(LASKE_EXPORT_ANNOUNCE_EMAIL=None)
def test_send_invoices_order_num_from_receivable_type(
    settings,
    _order_number_test_setup,
    send_invoices_to_laske_command,
    monkeypatch_laske_exporter_send,
    mock_sftp,
):
    receivable_type_rent = _order_number_test_setup[
        "service_unit"
    ].default_receivable_type_rent
    receivable_type_rent.sap_material_code = "rt-material-code"
    receivable_type_rent.sap_project_number = "rt-order-num"
    receivable_type_rent.save()

    send_invoices_to_laske_command.handle(
        service_unit_id=_order_number_test_setup["service_unit"].id
    )

    xml_tree = get_exported_file_as_tree(settings)
    line_item = xml_tree.find("./SBO_SalesOrder/LineItem")

    assert line_item.find("Material").text == "rt-material-code"
    assert line_item.find("WBS_Element").text == "rt-order-num"


@pytest.mark.django_db
@override_settings(LASKE_EXPORT_ANNOUNCE_EMAIL=None)
def test_send_invoices_order_num_from_lease(
    settings,
    _order_number_test_setup,
    send_invoices_to_laske_command,
    monkeypatch_laske_exporter_send,
    mock_sftp,
):
    """
    Make/Tontit SAP order item number should be populated from lease's internal
    order, when internal order is present.
    """
    _order_number_test_setup["lease"].internal_order = "lease-ordern"
    _order_number_test_setup["lease"].save()

    send_invoices_to_laske_command.handle(
        service_unit_id=_order_number_test_setup["service_unit"].id
    )

    xml_tree = get_exported_file_as_tree(settings)
    line_item = xml_tree.find("./SBO_SalesOrder/LineItem")

    assert (
        line_item.find("Material").text
        == _order_number_test_setup["lease"].type.sap_material_code
    )
    assert line_item.find("OrderItemNumber").text == "lease-ordern"


def test_export_sftp(monkeypatch, mock_sftp):
    """Mocked SFTP export, does not raise errors."""

    with tempfile.TemporaryDirectory() as directory:
        file_path = os.path.join(directory, "test_file")
        with open(file_path, "w") as f:
            f.write("<test>data</test>")

        monkeypatch.setattr(settings, "LASKE_EXPORT_ROOT", directory)
        monkeypatch.setattr(
            settings,
            "LASKE_SERVERS",
            {
                "export": {
                    "host": "localhost",
                    "port": 22,
                    "username": "testuser",
                    "password": "testpass",
                    "directory": "/export",
                    "key_type": "rsa",
                    "key": b"AAAAB3NzaC1yc2EAAAADAQABAAABgQCwd76MQfUDhAm7mkKNjT1LEsIdd4Xcx690jGm"
                    + b"p2dDQZz3z3fUZoAOdZDsVlbAOY5JkiERgs54I01Rgfjw3ns66jaZdE7CO0xGLnqM8peVm72m7"
                    + b"GBCAx8LR5oMJGETrcqcIEl7z6rAKP0Xml+TdwXVhPVH+kdnxfhL/51l0u+GZ50nL0FkGBbmAq"
                    + b"uY99dPzDg3SjgFKI+FkpctsjDjtCkq7JKJDALk+spKq2arZ1QZVonyMa6N/S87d8gECscSnJn"
                    + b"ZxuY1JCXj6KyiVq5NuTSR03YcLh2wrTS9VaU5ttu3lSUxBMWX9weSZwCzrD9xejYqTv2YNTms"
                    + b"Zb0U1nwyoiHIA8Iq3sA65UxQ/bODcVQBGvmyM3+TFoZr5pkq07i9jEWHNbZynkTHJSjI5T8fE"
                    + b"dIvBw3bmnFYDs4ZudxiF5Y5ZIsbtitQef/vh15npOgC5mpy5BPxlrYFr1PGynDbry4NFPJDBA"
                    + b"Q2YrPSTLkQl+Y+2hWJhbnCDLwQLm1PbYOCG/os= test@example.com",
                }
            },
        )
        laske_exporter = LaskeExporter(service_unit=ServiceUnitId.MAKE)
        laske_exporter.send(file_path)


@pytest.mark.django_db
@pytest.mark.parametrize(
    # Pass the ID to the test setup fixture
    "invoice_sales_order_adapter_billing_contact_test_setup",
    [ServiceUnitId.MAKE, ServiceUnitId.KAMA],
    indirect=True,
)
def test_export_updates_invoice_recipient_when_billing_contact_changed(
    settings,
    tmp_path,
    invoice_sales_order_adapter_billing_contact_test_setup,
    contact_factory: Callable[..., Contact],
    invoice_factory: Callable[..., Invoice],
    invoice_row_factory: Callable[..., InvoiceRow],
    tenant_factory: Callable[..., Tenant],
    tenant_contact_factory: Callable[..., TenantContact],
    monkeypatch_laske_exporter_send,
    mock_sftp,
):
    """
    When a BILLING TenantContact differs from invoice.recipient,
    export_invoices() must update invoice.recipient in the database to the
    current billing contact before sending to SAP.

    This helps to keep MVJ and SAP in sync with the same billing information.
    """
    # Set up a temporary directory for the export files, so we can check the exported XML.
    settings.LASKE_EXPORT_ROOT = str(tmp_path)

    # Given...
    lease: Lease = invoice_sales_order_adapter_billing_contact_test_setup["lease"]
    service_unit: ServiceUnit = invoice_sales_order_adapter_billing_contact_test_setup[
        "service_unit"
    ]
    tenant = tenant_factory(
        lease=lease,
        share_numerator=1,
        share_denominator=1,
        reference=None,
    )
    tenant_contact_person = contact_factory(
        first_name="Tenant", last_name="Contact Person", type=ContactType.PERSON
    )
    tenant_contact_factory(
        type=TenantContactType.TENANT,
        tenant=tenant,
        contact=tenant_contact_person,
        start_date=datetime.date(2026, 1, 1),
    )

    original_billing_person = contact_factory(
        first_name="Original",
        last_name="Billing Person",
        sap_customer_number="1111111111",
        type=ContactType.PERSON,
    )
    original_billing_contact = tenant_contact_factory(
        type=TenantContactType.BILLING,
        tenant=tenant,
        contact=original_billing_person,
        start_date=datetime.date(2026, 1, 1),
    )

    # Invoice for December 2026, originally issued to the active billing contact.
    billing_period_start_date = datetime.date(year=2026, month=12, day=1)
    billing_period_end_date = datetime.date(year=2026, month=12, day=31)

    invoice = invoice_factory(
        lease=lease,
        total_amount=Decimal("111.11"),
        billed_amount=Decimal("111.11"),
        outstanding_amount=Decimal("111.11"),
        recipient=original_billing_person,
        billing_period_start_date=billing_period_start_date,
        billing_period_end_date=billing_period_end_date,
    )
    invoicerow_receivable_type: ReceivableType = (
        invoice_sales_order_adapter_billing_contact_test_setup[
            "invoicerow_receivable_type"
        ]
    )
    invoice_row_factory(
        invoice=invoice,
        tenant=tenant,
        receivable_type=invoicerow_receivable_type,
        billing_period_start_date=billing_period_start_date,
        billing_period_end_date=billing_period_end_date,
        amount=Decimal("111.11"),
    )

    # When...
    # Original billing contact is ended before the billing period.
    original_billing_contact.end_date = datetime.date(2026, 11, 30)
    original_billing_contact.save()

    new_billing_person = contact_factory(
        first_name="New",
        last_name="Billing Person",
        sap_customer_number="2222222222",
        type=ContactType.PERSON,
    )
    tenant_contact_factory(
        type=TenantContactType.BILLING,
        tenant=tenant,
        contact=new_billing_person,
        start_date=billing_period_start_date,
    )

    exporter = LaskeExporter(service_unit=service_unit)
    exporter.export_invoices([invoice])

    # Then...
    # The invoice recipient in database should be updated to the new billing contact.
    invoice_from_db = Invoice.objects.get(id=invoice.pk)
    assert invoice_from_db.recipient == new_billing_person
    assert new_billing_person != original_billing_person

    # Invoice export should have the same recipient as the updated invoice recipient.
    files = glob(settings.LASKE_EXPORT_ROOT + "/MTIL_IN_*.xml")
    assert len(files) == 1
    exported_file = files[0]
    xml_tree = et.parse(exported_file)
    assert len(xml_tree.findall("./SBO_SalesOrder/BillingParty1")) == 1

    assert (
        xml_tree.find("./SBO_SalesOrder/BillingParty1/SAPCustomerID").text
        == new_billing_person.sap_customer_number
    )
    assert (
        new_billing_person.sap_customer_number
        != original_billing_person.sap_customer_number
    )
