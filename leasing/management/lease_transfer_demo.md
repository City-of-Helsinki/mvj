# Lease transfer demo

Use these commands only in a disposable development database.
The demo creates two leases in unit 1, with rents, contracts, collaterals,
shared contacts, existing destination duplicates and a historical tenant
contact.

From `api/`:

```sh
python manage.py bootstrap_lease_transfer_demo > /tmp/lease-transfer-demo.csv
python manage.py transfer_lease_to_service_unit /tmp/lease-transfer-demo.csv --dry-run
python manage.py transfer_lease_to_service_unit /tmp/lease-transfer-demo.csv
python manage.py cleanup_lease_transfer_demo
```
