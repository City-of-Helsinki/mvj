import csv

from django.core.management.base import BaseCommand

from leasing.management.commands.transfer_lease_to_service_unit import REQUIRED_HEADERS
from leasing.management.lease_transfer_demo import (
    DECISION_MAKER_NAME,
    INTENDED_USE_NAME,
    LEASE_IDENTIFIERS,
    RECEIVABLE_NAME,
    USER_EMAIL,
    bootstrap,
)


class Command(BaseCommand):
    help = "Create isolated data for manual lease-transfer testing."

    def handle(self, *args, **options):
        target_name, target_lessor_name = bootstrap()
        writer = csv.DictWriter(
            self.stdout, fieldnames=REQUIRED_HEADERS, lineterminator="\n"
        )
        writer.writeheader()
        for index, identifier in enumerate(LEASE_IDENTIFIERS, start=1):
            writer.writerow(
                {
                    "lease_identifier": identifier,
                    "target_service_unit_name": target_name,
                    "target_lessor_name": target_lessor_name,
                    "target_receivable_type_name": RECEIVABLE_NAME,
                    "target_intended_use_name": INTENDED_USE_NAME,
                    "transferrer_email": USER_EMAIL,
                    "decision_reference_number": f"HEL 2025-00000{index}",
                    "decision_maker_name": DECISION_MAKER_NAME,
                    "decision_date": "2025-01-01",
                    "decision_section": str(index),
                }
            )
        self.stderr.write("Lease transfer demo data created; CSV written to stdout.")
