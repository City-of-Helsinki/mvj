import json
import logging
import os
import tempfile
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from laske_export import sftp_manager
from laske_export.document.invoice_sales_order_adapter import (
    invoice_sales_order_adapter_factory,
)
from laske_export.document.sales_order import SalesOrder, SalesOrderContainer
from laske_export.enums import LaskeExportLogInvoiceStatus
from laske_export.models import LaskeExportLog, LaskeExportLogInvoiceItem
from leasing.enums import InvoiceType
from leasing.models import Invoice, ServiceUnit

if TYPE_CHECKING:
    from django.core.management.base import OutputWrapper

logger = logging.getLogger(__name__)


def create_sales_order_with_laske_values(service_unit: ServiceUnit) -> SalesOrder:
    sales_order = SalesOrder()

    for key, val in getattr(settings, "LASKE_VALUES").items():
        setattr(sales_order, key, val)

    sales_order.sender_id = service_unit.laske_sender_id
    sales_order.sales_org = service_unit.laske_sales_org
    return sales_order


class LaskeExporterError(Exception):
    pass


class LaskeExporter:
    def __init__(self, service_unit: ServiceUnit) -> None:
        self.message_output: "OutputWrapper | None" = None
        self.service_unit = service_unit
        self.sftp_manager = sftp_manager.SFTPManager(profile="export")
        self._check_export_directory()

    def _check_export_directory(self) -> None:
        export_root: str = getattr(settings, "LASKE_EXPORT_ROOT")
        if not os.path.isdir(export_root):
            raise LaskeExporterError(
                _('Directory "{}" does not exist. Please create it.').format(
                    export_root
                )
            )

        try:
            fp = tempfile.TemporaryFile(dir=export_root)
            fp.close()
        except PermissionError:
            raise LaskeExporterError(
                _('Can not create file in directory "{}".').format(export_root)
            )

    def save_to_file(self, xml_string: bytes, filename: str) -> None:
        full_path = os.path.join(getattr(settings, "LASKE_EXPORT_ROOT"), filename)

        with open(full_path, "wb") as fp:
            fp.write(xml_string)

    def send(self, filename: str) -> None:
        try:
            with self.sftp_manager as sftp:
                sftp.put(
                    localpath=os.path.join(
                        getattr(settings, "LASKE_EXPORT_ROOT"), filename
                    ),
                    remotepath=os.path.join(
                        getattr(settings, "LASKE_SERVERS")["export"]["directory"],
                        filename,
                    ),
                )
        except Exception as e:
            self.write_to_output("Error connecting to remote, send failed.: " + str(e))
            raise e

    def write_to_output(self, message: str) -> None:
        if not self.message_output:
            return

        self.message_output.write(message)

    def export_invoices(self, invoices: list[Invoice]) -> LaskeExportLog:
        """Export invoices as XML and send them to Laske SAP"""

        now = timezone.now()
        laske_export_log_entry = LaskeExportLog.objects.create(
            started_at=now, filename="", service_unit=self.service_unit
        )

        validated_orders: list[tuple[Invoice, SalesOrder]] = []
        log_invoices = []

        self.write_to_output("Going through {} invoices".format(len(invoices)))

        for invoice in invoices:
            invoice_log_item = LaskeExportLogInvoiceItem(
                invoice=invoice, laskeexportlog=laske_export_log_entry
            )
            log_invoices.append(invoice_log_item)

            self.write_to_output(" Invoice id {}".format(invoice.id))

            # If this invoice is a credit note, but the credited invoice has
            # not been sent to SAP, don't send the credit invoice either.
            # TODO This doesn't check if the credited invoice would be sent
            #   in this same export. Need to check if the SAP can handle it.
            if invoice.type == InvoiceType.CREDIT_NOTE and (
                not invoice.credited_invoice
                or not invoice.credited_invoice.sent_to_sap_at
            ):
                if invoice.credited_invoice:
                    self.write_to_output(
                        " Not sending invoice id {} because the credited invoice (id {}) "
                        "has not been sent to SAP.".format(
                            invoice.id, invoice.credited_invoice.id
                        )
                    )
                else:
                    self.write_to_output(
                        " Not sending invoice id {} because the credited invoice is unknown.".format(
                            invoice.id
                        )
                    )

                continue

            if not invoice.invoicing_date:
                invoice.invoicing_date = now.date()
                invoice.save()

            sales_order = create_sales_order_with_laske_values(invoice.service_unit)
            adapter = invoice_sales_order_adapter_factory(
                invoice=invoice,
                sales_order=sales_order,
                service_unit=self.service_unit,
                fill_priority_and_info=self.service_unit.laske_fill_priority_and_info,
            )
            try:
                adapter.set_values(update_invoice_recipient=True)
                sales_order.validate()

                validated_orders.append((invoice, sales_order))

                self.write_to_output(
                    " Added invoice id {} as invoice number {}".format(
                        invoice.id, invoice.number
                    )
                )

                invoice_log_item.status = LaskeExportLogInvoiceStatus.SENT
            except ValidationError as err:
                self.write_to_output(
                    (
                        f"Validation error occurred in #{invoice.number} ({invoice.id}) invoice. "
                        f"Errors: {'; '.join(err.messages)}"
                    )
                )
                logger.error(
                    f"Validation error occurred in #{invoice.number} ({invoice.id}) invoice: {invoice.id}: {err}",
                    exc_info=True,
                )
                invoice_log_item.status = LaskeExportLogInvoiceStatus.FAILED
                invoice_log_item.information = json.dumps(err.message_dict)
            finally:
                invoice_log_item.save()

        if validated_orders:
            self.write_to_output(
                "Added {} invoices to the export".format(len(validated_orders))
            )

            sales_order_container = SalesOrderContainer()
            sales_order_container.sales_orders = [
                sales_order for _, sales_order in validated_orders
            ]

            export_filename = "MTIL_IN_{}_{}_{:08}.xml".format(
                self.service_unit.laske_sender_id,
                self.service_unit.laske_sales_org,
                laske_export_log_entry.id,
            )
            laske_export_log_entry.filename = export_filename

            self.write_to_output("Export filename: {}".format(export_filename))

            xml_string = sales_order_container.to_xml_byte_string()

            self.save_to_file(xml_string, export_filename)

            self.write_to_output("Sending...")

            self.send(export_filename)

            self.write_to_output("Done.")

            for invoice, sales_order in validated_orders:
                invoice.sent_to_sap_at = now
                invoice.payment_reference = sales_order.payment_reference
            Invoice.objects.bulk_update(
                [invoice for invoice, _ in validated_orders],
                ["sent_to_sap_at", "payment_reference"],
            )

        # TODO: Log errors
        laske_export_log_entry.ended_at = timezone.now()
        laske_export_log_entry.is_finished = True
        laske_export_log_entry.save()

        return laske_export_log_entry  # type: ignore[no-any-return]
