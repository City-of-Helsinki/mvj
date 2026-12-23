from django.core.management.base import BaseCommand

from leasing.management.lease_transfer_demo import cleanup


class Command(BaseCommand):
    help = "Remove lease-transfer demo data, including transferred copies."

    def handle(self, *args, **options):
        cleanup()
        self.stdout.write("Lease transfer demo data removed.")
