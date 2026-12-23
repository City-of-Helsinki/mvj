import csv
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import TypeAlias, TypedDict

import sentry_sdk
from auditlog.models import LogEntry, LogEntryManager
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from leasing.enums import DecisionTypeKind
from leasing.models import Comment, Lease, ServiceUnit
from leasing.models.comment import CommentTopic
from leasing.models.contact import Contact
from leasing.models.contract import Collateral, Contract
from leasing.models.decision import Decision, DecisionMaker, DecisionType
from leasing.models.lease import IntendedUse
from leasing.models.receivable_type import ReceivableType
from leasing.models.rent import Rent
from leasing.models.tenant import Tenant, TenantContact
from users.models import User

logger = logging.getLogger(__name__)
stdout_handler = logging.StreamHandler(stream=sys.stdout)
logger.addHandler(stdout_handler)
logger.setLevel(logging.INFO)


REQUIRED_HEADERS = [
    "lease_identifier",
    "target_service_unit_name",
    "target_lessor_name",
    "target_receivable_type_name",
    "target_intended_use_name",
    "transferrer_email",
    "decision_reference_number",
    "decision_maker_name",
    "decision_date",
    "decision_section",
]

REPORT_HEADERS = {
    "csv_row": "Syötetiedoston rivi",
    "lease_identifier": "Vuokraustunnus",
    "tenant_contact_id": "Vuokralaisen yhteystiedon tunniste",
    "source_contact_id": "Lähtöyhteystiedon tunniste",
    "source_name": "Lähtöyhteystiedon nimi",
    "source_first_name": "Lähtöyhteystiedon etunimi",
    "source_last_name": "Lähtöyhteystiedon sukunimi",
    "source_business_id": "Lähtöyhteystiedon Y-tunnus",
    "source_deleted": "Lähtöyhteystiedon poistamisaika",
    "source_created_at": "Lähtöyhteystiedon luontiaika",
    "target_service_unit_id": "Kohdepalveluyksikön tunniste",
    "key_quality": "Tunnistetiedot",
    "action": "Suunniteltu toimenpide",
    "target_contact_id": "Kohdeyhteystiedon tunniste",
    "target_name": "Kohdeyhteystiedon nimi",
    "target_first_name": "Kohdeyhteystiedon etunimi",
    "target_last_name": "Kohdeyhteystiedon sukunimi",
    "target_business_id": "Kohdeyhteystiedon Y-tunnus",
    "target_deleted": "Kohdeyhteystiedon poistamisaika",
    "target_created_at": "Kohdeyhteystiedon luontiaika",
    "planned_source_contact_id": "Aiemman lähtöyhteystiedon tunniste",
    "different_fields": "Poikkeavat kentät",
}

REPORT_VALUES = {
    "name_and_business_id": "Nimi ja Y-tunnus",
    "name_only": "Vain nimi",
    "business_id_only": "Vain Y-tunnus",
    "missing_key": "Tunnistetiedot puuttuvat",
    "keep_inactive": "Säilytetään lähtöyksikössä (ei aktiivinen)",
    "ambiguous": "Useita vastaavia yhteystietoja",
    "reuse_existing": "Käytetään olemassa olevaa yhteystietoa",
    "reuse_planned": "Käytetään aiemmin luotavaa yhteystietoa",
    "create": "Luodaan uusi yhteystieto",
}

CONTACT_FIELD_LABELS = {
    "type": "Tyyppi",
    "first_name": "Etunimi",
    "last_name": "Sukunimi",
    "name": "Nimi",
    "care_of": "c/o",
    "business_id": "Y-tunnus",
    "address": "Osoite",
    "postal_code": "Postinumero",
    "city": "Kaupunki",
    "country": "Maa",
    "email": "Sähköposti",
    "phone": "Puhelinnumero",
    "language": "Kieli",
    "national_identification_number": "Henkilötunnus",
    "address_protection": "Turvakielto",
    "sap_customer_number": "SAP-asiakasnumero",
    "electronic_billing_address": "OVT-tunnus",
    "partner_code": "Kumppanikoodi",
    "is_lessor": "Vuokranantaja",
    "sap_sales_office": "SAP-myyntitoimisto",
    "note": "Huomautus",
}

"""Example CSV content:   # noqa: E501
lease_identifier,target_service_unit_name,target_lessor_name,target_receivable_type_name,target_intended_use_name,transferrer_email,decision_reference_number,decision_maker_name,decision_date,decision_section
A1234-123,Kaupunkitilan käyttö ja maanvuokraus,Kaupunkitilan käyttö ja maanvuokraus,Pysäköinti,Sähköauton latauspaikka,first.last@example.com,HEL 2025-0123456,Alueidenkäyttöpäällikkö,2025-03-30,123
"""

Errors: TypeAlias = list[str]


class TransferRow(TypedDict):
    lease_identifier: str
    target_service_unit_name: str
    target_lessor_name: str
    target_receivable_type_name: str
    target_intended_use_name: str
    transferrer_email: str
    decision_reference_number: str
    decision_maker_name: str
    decision_date: str
    decision_section: str


class Command(BaseCommand):
    help = "Transfer leases from one service unit to another"

    def add_arguments(self, parser):
        parser.add_argument("csv", type=str, help="Path to CSV file")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Perform the transfer in a transaction and roll back all changes.",
        )
        parser.add_argument(
            "--output",
            default="lease_transfer_report.csv",
            help="Path for the preflight CSV report (default: lease_transfer_report.csv).",
        )

    def handle(self, *args, **options):
        with sentry_sdk.new_scope() as sentry_scope:
            sentry_scope.set_tag("management_command", "transfer_lease_to_service_unit")
            sentry_scope.stop_auto_session_tracking()

            input_path = Path(options["csv"])
            output_path = Path(options["output"])
            if input_path.resolve() == output_path.resolve() or (
                input_path.exists()
                and output_path.exists()
                and os.path.samefile(input_path, output_path)
            ):
                raise CommandError("Report output must not be the input CSV file.")

            with open(options["csv"], "r") as file:
                reader: list[TransferRow] = csv.DictReader(file, delimiter=",")
                self.validate_headers(reader.fieldnames)
                rows = list(reader)

            logger.info("Read %d transfer row(s) from %s", len(rows), options["csv"])
            self.validate_rows(rows)
            logger.info("Validated %d transfer row(s)", len(rows))

            report, ambiguous = self.build_contact_report(rows)
            self.write_contact_report(report, options["output"])
            if ambiguous:
                raise CommandError(
                    "Multiple matching destination contacts found; review the preflight report."
                )

            if not options["dry_run"]:
                confirm = input("\nProceed with transfer? [y/N]: ")
                if confirm.lower() != "y":
                    logger.info("Transfer cancelled.")
                    return

            self.perform_transfer_leases(rows, dry_run=options["dry_run"])

    def validate_headers(self, fieldnames) -> None:
        """Validate that the CSV headers match the expected REQUIRED_HEADERS exactly.

        Raises:
            CommandError: If the headers do not match the expected format.
        """
        errors: Errors = []

        if len(fieldnames) != len(REQUIRED_HEADERS):
            errors.append(
                f"Must provide {len(REQUIRED_HEADERS)} headers, provided: {len(fieldnames)}"
            )
        for i, (expected, actual) in enumerate(zip(REQUIRED_HEADERS, fieldnames)):
            if expected != actual:
                errors.append(
                    f"CSV column {i + 1} must be '{expected}', but found '{actual}'. "
                    f"Expected exact order: {REQUIRED_HEADERS}"
                )

        if len(errors) > 0:
            for error in errors:
                logger.error(f"- {error}")
            raise CommandError(f"Invalid CSV headers, found {len(errors)} errors!")

    def get_target_objects_from_row(
        self, row: TransferRow, row_number=None
    ) -> tuple[tuple | None, Errors]:
        errors: Errors = []

        lease_identifier = row["lease_identifier"]
        target_service_unit_name = row["target_service_unit_name"]
        target_lessor_name = row["target_lessor_name"]
        target_receivable_type_name = row["target_receivable_type_name"]
        target_intended_use_name = row["target_intended_use_name"]
        decision_maker_name = row["decision_maker_name"]
        transferrer_email = row["transferrer_email"]

        lease, lease_errors = self._get_lease(lease_identifier, row_number)
        errors.extend(lease_errors)

        target_service_unit, service_unit_errors = self._get_service_unit(
            target_service_unit_name, row_number
        )
        errors.extend(service_unit_errors)

        target_lessor, lessor_errors = self._get_lessor(
            target_lessor_name, target_service_unit, row_number
        )
        errors.extend(lessor_errors)

        target_receivable_type, receivable_type_errors = self._get_receivable_type(
            target_receivable_type_name, target_service_unit, row_number
        )
        errors.extend(receivable_type_errors)

        target_intended_use, intended_use_errors = self._get_intended_use(
            target_intended_use_name, target_service_unit, row_number
        )
        errors.extend(intended_use_errors)

        decision_maker, decision_maker_errors = self._get_decision_maker(
            decision_maker_name, row_number
        )
        errors.extend(decision_maker_errors)

        transferrer_user, user_errors = self._get_transferrer_user(
            transferrer_email, row_number
        )
        errors.extend(user_errors)

        if len(errors) > 0:
            return (None, errors)

        target_objects = (
            lease,
            target_service_unit,
            target_lessor,
            target_receivable_type,
            target_intended_use,
            decision_maker,
            transferrer_user,
        )

        return (
            target_objects,
            [],
        )

    def validate_target_objects(
        self,
        lease: Lease,
        target_service_unit: ServiceUnit,
        target_lessor: Contact,
        target_receivable_type: ReceivableType,
        target_intended_use: IntendedUse,
        row_number=None,
    ) -> Errors:
        errors: Errors = []

        if lease.service_unit == target_service_unit:
            errors.append(
                f"Row {row_number}: Lease {lease.identifier} is already assigned to {target_service_unit}"
            )
        if target_lessor.service_unit != target_service_unit:
            errors.append(
                f"Row {row_number}: Lessor {target_lessor} does not belong to service unit {target_service_unit}"
            )
        if target_receivable_type.service_unit != target_service_unit:
            errors.append(
                f"Row {row_number}: Receivable type {target_receivable_type} does not belong to service unit "
                f"{target_service_unit}"
            )
        if target_intended_use.service_unit != target_service_unit:
            errors.append(
                f"Row {row_number}: Intended use {target_intended_use} does not belong to service unit "
                f"{target_service_unit}"
            )
        if lease.end_date is not None and lease.end_date <= timezone.now().date():
            errors.append(
                f"Row {row_number}: Lease {lease.identifier} has ended already! "
                f"'end_date' is {lease.end_date}"
            )

        return errors

    def validate_decision_info_from_row(
        self, row: TransferRow, row_number=None
    ) -> Errors:
        errors: Errors = []

        (
            decision_reference_number,
            decision_date,
            decision_section,
        ) = (
            row["decision_reference_number"],
            row["decision_date"],
            row["decision_section"],
        )
        if not all(
            [
                decision_reference_number,
                decision_date,
                decision_section,
            ]
        ):
            errors.append(
                f"Row {row_number}: All decision fields must be provided (reference number, date, section)"
            )

        try:
            datetime.strptime(decision_date, "%Y-%m-%d").date()
        except ValueError:
            errors.append(
                f"Row {row_number}: Decision date '{decision_date}' is not in the format YYYY-MM-DD"
            )
        if not decision_reference_number.startswith("HEL"):
            errors.append(
                f"Row {row_number}: Decision reference number '{decision_reference_number}' must start with 'HEL'"
            )
        if not decision_section.isdigit():
            errors.append(
                f"Row {row_number}: Decision section '{decision_section}' must contain only numbers"
            )

        return errors

    def get_decision_info_from_row(self, row: TransferRow):
        (
            decision_reference_number,
            decision_date,
            decision_section,
        ) = (
            row["decision_reference_number"],
            row["decision_date"],
            row["decision_section"],
        )

        decision_date_parsed = datetime.strptime(decision_date, "%Y-%m-%d").date()

        return (
            decision_reference_number,
            decision_date_parsed,
            decision_section,
        )

    def validate_rows(self, rows: list[TransferRow]) -> None:
        validation_errors: Errors = []

        for i, row in enumerate(rows, start=2):
            target_objects, lookup_errors = self.get_target_objects_from_row(
                row, row_number=i
            )
            validation_errors.extend(lookup_errors)

            if target_objects is not None:
                (
                    lease,
                    target_service_unit,
                    target_lessor,
                    target_receivable_type,
                    target_intended_use,
                    _decision_maker,
                    _transferrer_user,
                ) = target_objects

                target_object_errors = self.validate_target_objects(
                    lease,
                    target_service_unit,
                    target_lessor,
                    target_receivable_type,
                    target_intended_use,
                    row_number=i,
                )
                validation_errors.extend(target_object_errors)

            decision_info_errors = self.validate_decision_info_from_row(
                row, row_number=i
            )
            validation_errors.extend(decision_info_errors)

        if len(validation_errors) > 0:
            for error in validation_errors:
                logger.error(f"- {error}")
            raise CommandError(
                f"Validation failed with {len(validation_errors)} errors!"
            )

    @transaction.atomic
    def perform_single_transfer(
        self,
        lease: Lease,
        target_service_unit: ServiceUnit,
        lessor: Contact,
        receivable_type: ReceivableType,
        intended_use: IntendedUse,
        transferrer_user: User,
        decision_reference_number: str,
        decision_maker: DecisionMaker,
        decision_date: datetime.date,
        decision_section: str,
        copied_contacts: dict[tuple[int, int], Contact] | None = None,
    ):
        now = timezone.now()
        today = timezone.localdate(now)
        old_service_unit = lease.service_unit
        if copied_contacts is None:
            copied_contacts = {}

        lease.service_unit = target_service_unit
        lease.lessor = lessor
        lease.intended_use = intended_use
        lease.save(update_fields=["service_unit", "lessor", "intended_use"])

        # Set override_receivable_type on all Rents
        rents: QuerySet[Rent] = lease.rents.all()
        for rent in rents:
            rent.override_receivable_type = receivable_type
            rent.save(update_fields=["override_receivable_type"])

        self.transfer_contacts(lease, target_service_unit, today, copied_contacts)

        # Add note to Collateral's about the ServiceUnit transfer of the Lease
        contracts: QuerySet[Contract] = lease.contracts
        for contract in contracts.all():
            collaterals: QuerySet[Collateral] = contract.collaterals
            transfer_note = self.get_service_unit_transfer_note(
                target_service_unit, old_service_unit, now
            )
            for collateral in collaterals.all():
                if collateral.note:
                    collateral.note = f"{collateral.note} - {transfer_note}"
                else:
                    collateral.note = transfer_note

                collateral.save(update_fields=["note"])

        # Add a Comment about the transfer on the Lease
        comment_topic, _ = CommentTopic.objects.get_or_create(name="Vuokrauksen siirto")
        Comment.objects.create(
            lease=lease,
            topic=comment_topic,
            user=transferrer_user,
            text=self.get_service_unit_transfer_note(
                target_service_unit, old_service_unit, now
            ),
        )

        # Create a Decision for the transfer, with reference being the actual decision made
        decision_type, _ = DecisionType.objects.get_or_create(
            name="Muu päätös",
            kind=DecisionTypeKind.LEASE_SERVICE_UNIT_TRANSFER,
        )
        Decision.objects.create(
            lease=lease,
            reference_number=decision_reference_number,
            decision_maker=decision_maker,
            decision_date=decision_date,
            type=decision_type,
            section=decision_section,
        )

        # Make extra log entry in AuditLog regarding the service unit transfer
        log_entry_manager: LogEntryManager = LogEntry.objects
        log_entry_manager.log_create(
            lease,
            force_log=True,
            action=LogEntry.Action.UPDATE,
            actor=transferrer_user,
            changes={
                "service_unit_transfer": [
                    "None",
                    self.get_service_unit_transfer_note(
                        target_service_unit, old_service_unit, now
                    ),
                ]
            },
        )

        logger.info(
            "Prepared lease %s for transfer to %s",
            lease.identifier,
            target_service_unit,
        )

        return

    def transfer_contacts(self, lease, target_service_unit, today, copied_contacts):
        tenants: QuerySet[Tenant] = lease.tenants.all()
        for tenant in tenants:
            original_tenant_contacts = list(
                TenantContact.objects.filter(tenant=tenant).select_related("contact")
            )
            for tenant_contact in original_tenant_contacts:
                if (
                    tenant_contact.start_date and tenant_contact.start_date > today
                ) or (tenant_contact.end_date and tenant_contact.end_date < today):
                    logger.info(
                        "Lease %s: kept inactive contact %s for tenant %s",
                        lease.identifier,
                        tenant_contact.contact_id,
                        tenant.pk,
                    )
                    continue
                contact = tenant_contact.contact
                original_contact_id = contact.pk
                cache_key = (target_service_unit.pk, original_contact_id)
                target_contact = copied_contacts.get(cache_key)
                if target_contact is None:
                    matches = self.find_matching_contacts(contact, target_service_unit)
                    try:
                        target_contact = matches.get()
                    except Contact.MultipleObjectsReturned as error:
                        raise CommandError(
                            f"Multiple matching destination contacts for source contact {original_contact_id}."
                        ) from error
                    except Contact.DoesNotExist:
                        contact.pk = None
                        contact._state.adding = True
                        contact.service_unit = target_service_unit
                        contact.save()
                        target_contact = contact
                        logger.info(
                            "Lease %s: copied contact %s to contact %s",
                            lease.identifier,
                            original_contact_id,
                            target_contact.pk,
                        )
                    copied_contacts[cache_key] = target_contact
                tenant_contact.contact = target_contact
                tenant_contact.save(update_fields=["contact"])
                logger.info(
                    "Lease %s: linked contact %s to target contact %s for tenant %s",
                    lease.identifier,
                    original_contact_id,
                    target_contact.pk,
                    tenant.pk,
                )

    def find_matching_contacts(
        self, contact: Contact, target_service_unit: ServiceUnit
    ):
        if not contact.name and not contact.business_id:
            return Contact.objects.none()
        name = (
            Q(name=contact.name) if contact.name else Q(name__isnull=True) | Q(name="")
        )
        business_id = (
            Q(business_id=contact.business_id)
            if contact.business_id
            else Q(business_id__isnull=True) | Q(business_id="")
        )
        return Contact.objects.filter(
            name, business_id, service_unit=target_service_unit
        )

    def build_contact_report(self, rows: list[TransferRow]):
        report = []
        ambiguous = False
        planned_by_key: dict[tuple, Contact] = {}
        planned_by_source: dict[tuple, Contact] = {}
        today = timezone.localdate()
        for row_number, row in enumerate(rows, start=2):
            target_objects, errors = self.get_target_objects_from_row(row, row_number)
            if target_objects is None:
                raise CommandError(f"Row {row_number}: {'; '.join(errors)}")
            lease, target_unit = target_objects[:2]
            tenant_contacts = TenantContact.objects.filter(
                tenant__lease=lease
            ).select_related("contact")
            for tenant_contact in tenant_contacts:
                contact = tenant_contact.contact
                key = (target_unit.pk, contact.name or "", contact.business_id or "")
                source_key = (target_unit.pk, contact.pk)
                quality = self.contact_key_quality(contact)
                entry = {
                    "csv_row": row_number,
                    "lease_identifier": row["lease_identifier"],
                    "tenant_contact_id": tenant_contact.pk,
                    "source_contact_id": contact.pk,
                    **self.report_contact_details("source", contact),
                    "target_service_unit_id": target_unit.pk,
                    "key_quality": quality,
                    "action": "",
                    "target_contact_id": "",
                    "planned_source_contact_id": "",
                    "different_fields": "",
                }
                if (
                    tenant_contact.start_date and tenant_contact.start_date > today
                ) or (tenant_contact.end_date and tenant_contact.end_date < today):
                    entry["action"] = "keep_inactive"
                    report.append(entry)
                    continue
                matches = list(
                    self.find_matching_contacts(contact, target_unit).order_by("pk")
                )
                if matches:
                    action = "ambiguous" if len(matches) > 1 else "reuse_existing"
                    ambiguous = ambiguous or action == "ambiguous"
                    report.extend(
                        {
                            **entry,
                            "action": action,
                            "target_contact_id": match.pk,
                            **self.report_contact_details("target", match),
                            "different_fields": self.contact_differences(
                                contact, match
                            ),
                        }
                        for match in matches
                    )
                    continue
                planned = planned_by_source.get(source_key)
                if planned is None and quality != "missing_key":
                    planned = planned_by_key.get(key)
                if planned is not None:
                    report.append(
                        {
                            **entry,
                            "action": "reuse_planned",
                            "planned_source_contact_id": planned.pk,
                            **self.report_contact_details("target", planned),
                            "different_fields": self.contact_differences(
                                contact, planned
                            ),
                        }
                    )
                else:
                    report.append({**entry, "action": "create"})
                    planned_by_source[source_key] = contact
                    if quality != "missing_key":
                        planned_by_key[key] = contact
        return report, ambiguous

    def report_contact_details(self, prefix: str, contact: Contact) -> dict:
        return {
            f"{prefix}_name": contact.name or "",
            f"{prefix}_first_name": contact.first_name or "",
            f"{prefix}_last_name": contact.last_name or "",
            f"{prefix}_business_id": contact.business_id or "",
            f"{prefix}_deleted": contact.deleted.isoformat() if contact.deleted else "",
            f"{prefix}_created_at": (
                contact.created_at.isoformat() if contact.created_at else ""
            ),
        }

    def contact_key_quality(self, contact: Contact) -> str:
        if contact.name and contact.business_id:
            return "name_and_business_id"
        if contact.name:
            return "name_only"
        if contact.business_id:
            return "business_id_only"
        return "missing_key"

    def contact_differences(self, source: Contact, target: Contact) -> str:
        excluded = {
            "id",
            "service_unit",
            "created_at",
            "modified_at",
            "deleted",
            "deleted_by_cascade",
        }
        return "; ".join(
            CONTACT_FIELD_LABELS.get(field.name, field.name)
            for field in Contact._meta.concrete_fields
            if field.name not in excluded
            and getattr(source, field.attname) != getattr(target, field.attname)
        )

    def write_contact_report(self, report, output_file):
        try:
            descriptor = os.open(
                output_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=REPORT_HEADERS.values())
                writer.writeheader()
                for entry in report:
                    writer.writerow(
                        {
                            label: self.report_cell(
                                REPORT_VALUES.get(entry.get(key), entry.get(key))
                                if key in {"action", "key_quality"}
                                else entry.get(key, "")
                            )
                            for key, label in REPORT_HEADERS.items()
                        }
                    )
        except OSError as error:
            raise CommandError(f"Could not write preflight report: {error}") from error
        logger.info(
            "Preflight report written to %s; it contains customer data.", output_file
        )

    def report_cell(self, value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    def perform_transfer_leases(
        self, rows: list[TransferRow], dry_run: bool = False
    ) -> None:
        copied_contacts: dict[tuple[int, int], Contact] = {}
        logger.info(
            "%s %d lease transfer(s)",
            "Simulating" if dry_run else "Starting",
            len(rows),
        )
        try:
            with transaction.atomic():
                for i, row in enumerate(rows, start=2):
                    (
                        target_objects,
                        target_errors,
                    ) = self.get_target_objects_from_row(row, row_number=i)
                    if target_objects is None:
                        for error in target_errors:
                            logger.error(f"- {error}")
                        raise CommandError(
                            f"Row {i}: Could not get target objects, found {len(target_errors)} errors!"
                        )
                    (
                        lease,
                        target_service_unit,
                        target_lessor,
                        target_receivable_type,
                        target_intended_use,
                        decision_maker,
                        transferrer_user,
                    ) = target_objects

                    (
                        decision_reference_number,
                        decision_date,
                        decision_section,
                    ) = self.get_decision_info_from_row(row)

                    logger.info(
                        f"Row {i}: Transferring {lease.identifier} to service unit {target_service_unit}"
                    )
                    self.perform_single_transfer(
                        lease,
                        target_service_unit,
                        target_lessor,
                        target_receivable_type,
                        target_intended_use,
                        transferrer_user,
                        decision_reference_number,
                        decision_maker,
                        decision_date,
                        decision_section,
                        copied_contacts,
                    )

                if dry_run:
                    transaction.set_rollback(True)

        except CommandError:
            logger.error("Transfer failed; all changes were rolled back.")
            raise
        except Exception as e:
            logger.error("Transfer failed; all changes were rolled back.")
            raise CommandError(f"Transfer failed: {str(e)}")

        if dry_run:
            logger.info(
                "Dry run complete: %d transfer(s) simulated; all changes rolled back.",
                len(rows),
            )
        else:
            logger.info("Transfer complete: %d lease(s) transferred.", len(rows))

    def get_service_unit_transfer_note(
        self, target_service_unit, old_service_unit, now: datetime
    ):
        return f"Vuokraus siirretty {now.strftime('%d.%m.%Y')} palveluyksiköstä {old_service_unit} → {target_service_unit}"  # noqa: E501

    def _get_lease(
        self, lease_identifier: str, row_number: int
    ) -> tuple[Lease | None, Errors]:
        """Get lease by identifier. Returns (lease, errors)."""
        try:
            lease = Lease.objects.get(identifier__identifier=lease_identifier)
            return lease, []
        except Lease.DoesNotExist:
            return None, [f"Row {row_number}: Lease {lease_identifier} does not exist"]
        except Lease.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple leases with identifier {lease_identifier} exist"
            ]

    def _get_service_unit(
        self, name: str, row_number: int
    ) -> tuple[ServiceUnit | None, Errors]:
        """Get service unit by name. Returns (service_unit, errors)."""
        try:
            service_unit = ServiceUnit.objects.get(name=name)
            return service_unit, []
        except ServiceUnit.DoesNotExist:
            return None, [f"Row {row_number}: Service unit {name} does not exist"]
        except ServiceUnit.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple service units named {name} exist"
            ]

    def _get_lessor(
        self, name: str, service_unit: ServiceUnit | None, row_number: int
    ) -> tuple[Contact | None, Errors]:
        """Get lessor by name and service unit. Returns (contact, errors)."""
        if not service_unit:
            return None, []  # Error already captured in service unit lookup

        try:
            contact = Contact.objects.get(
                name=name, is_lessor=True, service_unit=service_unit
            )
            return contact, []
        except Contact.DoesNotExist:
            return None, [
                f"Row {row_number}: Lessor {name} does not exist for service unit {service_unit}"
            ]
        except Contact.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple lessors named {name} exist for service unit {service_unit}"
            ]

    def _get_receivable_type(
        self, name: str, service_unit: ServiceUnit | None, row_number: int
    ) -> tuple[ReceivableType | None, Errors]:
        """Get receivable type by name and service unit. Returns (receivable_type, errors)."""
        if not service_unit:
            return None, []  # Error already captured in service unit lookup

        try:
            receivable_type = ReceivableType.objects.get(
                name=name, service_unit=service_unit, is_active=True
            )
            return receivable_type, []
        except ReceivableType.DoesNotExist:
            return None, [
                f"Row {row_number}: Receivable type {name} does not exist for service unit {service_unit}"
            ]
        except ReceivableType.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple receivable types named {name} exist for service unit {service_unit}"
            ]

    def _get_intended_use(
        self, name: str, service_unit: ServiceUnit | None, row_number: int
    ) -> tuple[IntendedUse | None, Errors]:
        """Get intended use by name and service unit. Returns (intended_use, errors)."""
        if not service_unit:
            return None, []  # Error already captured in service unit lookup

        try:
            intended_use = IntendedUse.objects.get(
                name=name, service_unit=service_unit, is_active=True
            )
            return intended_use, []
        except IntendedUse.DoesNotExist:
            return None, [
                f"Row {row_number}: Intended use {name} does not exist for service unit {service_unit}"
            ]
        except IntendedUse.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple intended uses named {name} exist for service unit {service_unit}"
            ]

    def _get_decision_maker(
        self, name: str, row_number: int
    ) -> tuple[DecisionMaker | None, Errors]:
        """Get decision maker by name. Returns (decision_maker, errors)."""
        try:
            decision_maker = DecisionMaker.objects.get(name=name)
            return decision_maker, []
        except DecisionMaker.DoesNotExist:
            return None, [f"Row {row_number}: Decision maker {name} does not exist"]
        except DecisionMaker.MultipleObjectsReturned:
            return None, [
                f"Row {row_number}: Multiple decision makers named {name} exist"
            ]

    def _get_transferrer_user(
        self, email: str, row_number: int
    ) -> tuple[User | None, Errors]:
        """Get user by email. Returns (user, errors)."""
        try:
            user = User.objects.get(email=email)
            return user, []
        except User.DoesNotExist:
            return None, [f"Row {row_number}: User with email {email} does not exist"]
        except User.MultipleObjectsReturned:
            return None, [f"Row {row_number}: Multiple users with email {email} exist"]
