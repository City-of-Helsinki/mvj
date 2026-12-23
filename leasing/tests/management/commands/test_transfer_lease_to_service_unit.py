import datetime
from typing import TypeAlias
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import QuerySet

from leasing.enums import ContactType, DecisionTypeKind, TenantContactType
from leasing.management.commands.transfer_lease_to_service_unit import (
    REQUIRED_HEADERS,
    Command,
    TransferRow,
)
from leasing.models.comment import Comment
from leasing.models.contact import Contact
from leasing.models.contract import Collateral, Contract
from leasing.models.decision import Decision, DecisionMaker
from leasing.models.lease import IntendedUse, Lease
from leasing.models.receivable_type import ReceivableType
from leasing.models.rent import Rent
from leasing.models.service_unit import ServiceUnit
from leasing.models.tenant import TenantContact
from leasing.tests.factories import ContactFactory, TenantFactory
from users.models import User

OldValue: TypeAlias = str
NewValue: TypeAlias = str

COLLATERAL_NOTES_INITIAL = "Initial collateral notes."


@pytest.fixture
def command_instance():
    return Command()


@pytest.fixture(scope="function")
def single_lease_transfer_setup(
    lease_factory,
    contact_factory: ContactFactory,
    tenant_factory: TenantFactory,
    tenant_contact_factory,
    receivable_type_factory,
    intended_use_factory,
    rent_factory,
    contract_factory,
    collateral_factory,
    service_unit_factory,
    user_factory,
    decision_maker_factory,
) -> tuple[
    Lease,
    ServiceUnit,
    Contact,
    ReceivableType,
    IntendedUse,
    User,
    str,
    DecisionMaker,
    str,
    str,
]:
    # Django fixture loading in `leasing/tests/conftest.py:django_db_setup` is messing up django-auditlog
    # The only way to recover for this test I found is registering the models again.
    models = [Lease, Contact, Rent, Collateral, Decision]
    for model in models:
        if not auditlog.contains(model):
            auditlog.register(model)

    source_service_unit: ServiceUnit = service_unit_factory()
    source_lessor: Contact = contact_factory(
        type=ContactType.UNIT, service_unit=source_service_unit
    )
    source_receivable_type: ReceivableType = receivable_type_factory(
        service_unit=source_service_unit,
    )
    source_intended_use: IntendedUse = intended_use_factory(
        service_unit=source_service_unit
    )
    lease: Lease = lease_factory(
        service_unit=source_service_unit,
        lessor=source_lessor,
        intended_use=source_intended_use,
        end_date=datetime.date(2030, 12, 31),
    )
    rent_factory(
        lease=lease,
        override_receivable_type=source_receivable_type,
    )
    contract: Contract = contract_factory(lease=lease)
    collateral_factory(contract=contract, note=COLLATERAL_NOTES_INITIAL)
    contact_1, contact_2 = contact_factory.create_batch(
        2, type=ContactType.PERSON, service_unit=source_service_unit
    )
    tenant_1, tenant_2 = tenant_factory.create_batch(
        2, lease=lease, share_numerator=1, share_denominator=2
    )
    tenant_contact_factory(
        tenant=tenant_1,
        contact=contact_1,
        type=TenantContactType.TENANT,
        start_date=datetime.date(2025, 1, 1),
    )
    tenant_contact_factory(
        tenant=tenant_2,
        contact=contact_2,
        type=TenantContactType.TENANT,
        start_date=datetime.date(2025, 1, 1),
    )

    target_service_unit: ServiceUnit = service_unit_factory(name="Target Service Unit")
    target_lessor: Contact = contact_factory(
        name="Target Lessor",
        type=ContactType.UNIT,
        service_unit=target_service_unit,
        is_lessor=True,
    )
    target_receivable_type: ReceivableType = receivable_type_factory(
        name="Target Receivable Type", service_unit=target_service_unit
    )
    target_intended_use: IntendedUse = intended_use_factory(
        name="Target Intended Use", service_unit=target_service_unit
    )
    transferrer_user = user_factory(email="transferrer@localhost")

    decision_reference_number = "HEL 2025-001122"
    decision_maker = decision_maker_factory(name="Decision Maker")
    decision_date = "2025-09-30"
    decision_section = "0123"

    return (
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
    )


@pytest.mark.django_db
def test_transfer_reuses_contact_shared_by_tenants(
    single_lease_transfer_setup, command_instance: Command
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_service_unit = lease.service_unit
    tenant_contacts = list(TenantContact.objects.filter(tenant__lease=lease))
    shared_contact = tenant_contacts[0].contact
    shared_contact.name = "Shared company"
    shared_contact.business_id = "1234567-8"
    shared_contact.save()
    tenant_contacts[1].contact = shared_contact
    tenant_contacts[1].save()
    original_metadata = {
        tenant_contact.pk: (tenant_contact.type, tenant_contact.start_date)
        for tenant_contact in tenant_contacts
    }

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    for tenant_contact in tenant_contacts:
        tenant_contact.refresh_from_db()
        assert (tenant_contact.type, tenant_contact.start_date) == original_metadata[
            tenant_contact.pk
        ]
    assert tenant_contacts[0].contact_id == tenant_contacts[1].contact_id
    assert (
        Contact.objects.filter(
            service_unit=target_service_unit,
            name="Shared company",
            business_id="1234567-8",
        ).count()
        == 1
    )
    assert Contact.objects.filter(
        pk=shared_contact.pk, service_unit=source_service_unit
    ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("different_field", [None, "note", "email", "first_name"])
def test_transfer_reuses_matching_contact_without_modifying_it(
    single_lease_transfer_setup,
    command_instance: Command,
    contact_factory,
    different_field,
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_unit = lease.service_unit
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    source = tenant_contact.contact
    source.name = "Existing company"
    source.business_id = "1234567-8"
    source.note = "Original note"
    source.email = "source@example.invalid"
    source.first_name = "Example"
    source.save()
    target_values = {
        "name": source.name,
        "business_id": source.business_id,
        "note": source.note,
        "email": source.email,
        "first_name": source.first_name,
    }
    if different_field:
        target_values[different_field] = "Different"
    existing = contact_factory(service_unit=target_service_unit, **target_values)
    existing_values = Contact.objects.values().get(pk=existing.pk)

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    tenant_contact.refresh_from_db()
    assert tenant_contact.contact_id == existing.pk
    assert Contact.objects.values().get(pk=existing.pk) == existing_values
    source.refresh_from_db()
    assert source.service_unit == source_unit
    assert source.note == "Original note"


@pytest.mark.django_db
def test_transfer_rolls_back_for_multiple_exact_destination_matches(
    single_lease_transfer_setup, command_instance: Command, contact_factory
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_unit = lease.service_unit
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    source = tenant_contact.contact
    source.name = "Company"
    source.business_id = "1234567-8"
    source.save()
    first = contact_factory(
        service_unit=target_service_unit,
        name=source.name,
        business_id=source.business_id,
    )
    second = contact_factory(
        service_unit=target_service_unit,
        name=source.name,
        business_id=source.business_id,
    )

    with pytest.raises(CommandError, match="Multiple matching destination contacts"):
        command_instance.perform_single_transfer(*single_lease_transfer_setup)

    lease.refresh_from_db()
    tenant_contact.refresh_from_db()
    assert lease.service_unit == source_unit
    assert tenant_contact.contact_id == source.pk
    assert Contact.objects.filter(pk__in=[source.pk, first.pk, second.pk]).count() == 3


@pytest.mark.django_db
def test_transfer_preserves_source_contact_used_by_another_lease(
    single_lease_transfer_setup,
    command_instance: Command,
    lease_factory,
    tenant_factory,
    tenant_contact_factory,
    contact_factory,
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_service_unit = lease.service_unit
    source_link = TenantContact.objects.filter(tenant__lease=lease).first()
    assert source_link is not None
    source = source_link.contact
    source.name = "Shared company"
    source.business_id = "1234567-8"
    source.note = "Source note"
    source.save()
    canonical = contact_factory(
        service_unit=target_service_unit,
        name=source.name,
        business_id=source.business_id,
        note=source.note,
    )
    other_lease = lease_factory(service_unit=source_service_unit)
    other_tenant = tenant_factory(lease=other_lease)
    other_link = tenant_contact_factory(
        tenant=other_tenant,
        contact=source,
        type=TenantContactType.TENANT,
        start_date=datetime.date(2025, 1, 1),
    )

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    source_link.refresh_from_db()
    other_link.refresh_from_db()
    source.refresh_from_db()
    assert source_link.contact_id == canonical.pk
    assert other_link.contact_id == source.pk
    assert source.service_unit == source_service_unit
    assert source.note == "Source note"


@pytest.mark.django_db
def test_transfer_reuses_contact_across_leases(
    single_lease_transfer_setup,
    command_instance: Command,
    lease_factory,
    tenant_factory,
    tenant_contact_factory,
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    first_tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert first_tenant_contact is not None
    shared_contact = first_tenant_contact.contact
    shared_contact.name = "Shared company"
    shared_contact.business_id = "1234567-8"
    shared_contact.save()
    second_lease = lease_factory(service_unit=lease.service_unit)
    second_tenant = tenant_factory(lease=second_lease)
    second_tenant_contact = tenant_contact_factory(
        tenant=second_tenant,
        contact=shared_contact,
        type=TenantContactType.TENANT,
        start_date=datetime.date(2025, 1, 1),
    )

    command_instance.perform_single_transfer(*single_lease_transfer_setup)
    command_instance.perform_single_transfer(
        second_lease, *single_lease_transfer_setup[1:]
    )

    first_tenant_contact.refresh_from_db()
    second_tenant_contact.refresh_from_db()
    assert first_tenant_contact.contact_id == second_tenant_contact.contact_id
    assert (
        Contact.objects.filter(
            service_unit=target_service_unit,
            name="Shared company",
            business_id="1234567-8",
        ).count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize("source_name,target_name", [(None, ""), ("", None)])
def test_transfer_normalizes_missing_key_components(
    single_lease_transfer_setup,
    command_instance,
    contact_factory,
    source_name,
    target_name,
):
    lease, target = single_lease_transfer_setup[:2]
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    source = tenant_contact.contact
    source.name = source_name
    source.business_id = "1234567-8"
    source.save()
    existing = contact_factory(
        service_unit=target, name=target_name, business_id=source.business_id
    )

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    tenant_contact.refresh_from_db()
    assert tenant_contact.contact_id == existing.pk


@pytest.mark.django_db
def test_transfer_reuses_copy_for_distinct_contacts_with_matching_details(
    single_lease_transfer_setup, command_instance: Command
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_unit = lease.service_unit
    tenant_contacts = list(TenantContact.objects.filter(tenant__lease=lease))
    source_ids = [tenant_contact.contact_id for tenant_contact in tenant_contacts]
    assert source_ids[0] != source_ids[1]
    for tenant_contact in tenant_contacts:
        contact = tenant_contact.contact
        contact.name = "Matching company"
        contact.business_id = "1234567-8"
        contact.note = "Same details"
        contact.save()

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    for tenant_contact in tenant_contacts:
        tenant_contact.refresh_from_db()
    assert tenant_contacts[0].contact_id == tenant_contacts[1].contact_id
    assert tenant_contacts[0].contact.service_unit == target_service_unit
    assert (
        Contact.objects.filter(pk__in=source_ids, service_unit=source_unit).count() == 2
    )


@pytest.mark.django_db
def test_transfer_batch_reuses_same_contact_without_duplicate_key(
    single_lease_transfer_setup,
    command_instance: Command,
    lease_factory,
    tenant_factory,
    tenant_contact_factory,
):
    (
        lease,
        target,
        lessor,
        receivable,
        intended_use,
        user,
        reference,
        decision_maker,
        decision_date,
        section,
    ) = single_lease_transfer_setup
    source_link = TenantContact.objects.filter(tenant__lease=lease).first()
    assert source_link is not None
    source = source_link.contact
    source.name = None
    source.business_id = None
    source.save()
    other_lease = lease_factory(service_unit=lease.service_unit)
    other_tenant = tenant_factory(lease=other_lease)
    other_link = tenant_contact_factory(
        tenant=other_tenant,
        contact=source,
        type=TenantContactType.TENANT,
        start_date=datetime.date(2025, 1, 1),
    )
    row: TransferRow = {
        "lease_identifier": lease.identifier.identifier,
        "target_service_unit_name": target.name,
        "target_lessor_name": lessor.name,
        "target_receivable_type_name": receivable.name,
        "target_intended_use_name": intended_use.name,
        "transferrer_email": user.email,
        "decision_reference_number": reference,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": section,
    }
    other_row: TransferRow = {
        **row,
        "lease_identifier": other_lease.identifier.identifier,
    }

    command_instance.perform_transfer_leases([row, other_row])

    source_link.refresh_from_db()
    other_link.refresh_from_db()
    assert source_link.contact_id == other_link.contact_id
    assert source_link.contact_id != source.pk
    assert Contact.objects.filter(
        pk=source.pk, service_unit=source.service_unit
    ).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "start_offset,end_offset,should_copy",
    [
        (-1, -1, False),
        (-1, 0, True),
        (0, None, True),
        (1, None, False),
    ],
)
def test_transfer_respects_contact_period(
    single_lease_transfer_setup,
    command_instance: Command,
    start_offset,
    end_offset,
    should_copy,
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    original_id = tenant_contact.contact_id
    today = datetime.date(2025, 9, 30)
    tenant_contact.start_date = today + datetime.timedelta(days=start_offset)
    tenant_contact.end_date = (
        today + datetime.timedelta(days=end_offset) if end_offset is not None else None
    )
    tenant_contact.save(update_fields=["start_date", "end_date"])
    mock_now = datetime.datetime(2025, 9, 30, 9, 30, tzinfo=datetime.timezone.utc)

    with patch("django.utils.timezone.now", return_value=mock_now):
        command_instance.perform_single_transfer(*single_lease_transfer_setup)

    tenant_contact.refresh_from_db()
    assert (tenant_contact.contact_id != original_id) == should_copy
    if should_copy:
        assert tenant_contact.contact.service_unit == target_service_unit


@pytest.mark.django_db
def test_transfer_keeps_archived_contact_linked_in_source_unit(
    single_lease_transfer_setup, command_instance: Command
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    source_service_unit = lease.service_unit
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    archived_contact = tenant_contact.contact
    archived_contact.name = "Archived company"
    archived_contact.business_id = "1234567-8"
    archived_contact.save()
    tenant_contact.end_date = datetime.date(2025, 9, 29)
    tenant_contact.save(update_fields=["end_date"])

    mock_now = datetime.datetime(2025, 9, 30, 9, 30, 0, tzinfo=datetime.timezone.utc)
    with patch("django.utils.timezone.now", return_value=mock_now):
        command_instance.perform_single_transfer(*single_lease_transfer_setup)

    tenant_contact.refresh_from_db()
    lease.refresh_from_db()
    assert lease.service_unit == target_service_unit
    assert tenant_contact.contact_id == archived_contact.pk
    assert tenant_contact.end_date == datetime.date(2025, 9, 29)
    assert Contact.objects.filter(
        pk=archived_contact.pk, service_unit=source_service_unit
    ).exists()
    assert not Contact.all_objects.filter(
        service_unit=target_service_unit,
        name="Archived company",
        business_id="1234567-8",
    ).exists()


@pytest.mark.django_db
def test_transfer_does_not_merge_contacts_without_duplicate_key(
    single_lease_transfer_setup, command_instance: Command
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    tenant_contacts = list(TenantContact.objects.filter(tenant__lease=lease))
    for tenant_contact in tenant_contacts:
        contact = tenant_contact.contact
        contact.name = None
        contact.business_id = None
        contact.save()

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    for tenant_contact in tenant_contacts:
        tenant_contact.refresh_from_db()
        assert tenant_contact.contact.service_unit == target_service_unit
    assert tenant_contacts[0].contact_id != tenant_contacts[1].contact_id


@pytest.mark.django_db
def test_transfer_does_not_match_only_on_name(
    single_lease_transfer_setup, command_instance: Command, contact_factory
):
    lease, target_service_unit = single_lease_transfer_setup[:2]
    tenant_contact = TenantContact.objects.filter(tenant__lease=lease).first()
    assert tenant_contact is not None
    source_contact = tenant_contact.contact
    source_contact.name = "Company"
    source_contact.business_id = "1234567-8"
    source_contact.save()
    other_contact = contact_factory(
        service_unit=target_service_unit, name="Company", business_id="2345678-9"
    )

    command_instance.perform_single_transfer(*single_lease_transfer_setup)

    tenant_contact.refresh_from_db()
    assert tenant_contact.contact_id != other_contact.pk
    assert tenant_contact.contact.service_unit == target_service_unit
    assert tenant_contact.contact.business_id == source_contact.business_id


@pytest.mark.django_db
def test_perform_single_transfer(
    single_lease_transfer_setup, command_instance: Command
):
    mock_now = datetime.datetime(2025, 9, 30, 9, 30, 0, tzinfo=datetime.timezone.utc)
    (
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
    ) = single_lease_transfer_setup
    source_service_unit = lease.service_unit
    source_lessor = lease.lessor
    source_intended_use = lease.intended_use
    source_receivable_type = lease.rents.first().override_receivable_type

    with patch("django.utils.timezone.now", return_value=mock_now):
        command_instance.perform_single_transfer(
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
        )
    lease: Lease
    lease.refresh_from_db()
    assert lease.service_unit == target_service_unit
    assert lease.lessor == target_lessor
    assert lease.intended_use == target_intended_use

    lease_log_entries = LogEntry.objects.get_for_object(lease)
    assert (
        lease_log_entries.count() == 3
    ), "There should be three log entries for the lease."
    lease_log_entry = lease_log_entries[
        1
    ]  # Second entry is correct, first entry should be custom LogEntry

    lease_changes: dict[str, tuple[OldValue, NewValue]] = (
        lease_log_entry.changes
    )  # Typed as tuple but is list with the tuples shape

    assert [str(source_service_unit.id), str(target_service_unit.id)] == lease_changes[
        "service_unit"
    ]
    assert [str(source_lessor.id), str(target_lessor.id)] == lease_changes["lessor"]
    assert [str(source_intended_use.id), str(target_intended_use.id)] == lease_changes[
        "intended_use"
    ]

    for tenant in lease.tenants.all():
        for contact in tenant.contacts.all():
            assert contact.service_unit == target_service_unit
            contact_log_entries = LogEntry.objects.get_for_object(contact)
            assert len(contact_log_entries) == 1
            assert contact_log_entries[0].action == LogEntry.Action.CREATE

    rents: QuerySet[Rent] = lease.rents.all()
    assert rents.count() == 1, "There should be one rent associated with the lease."

    for rent in rents:
        assert rent.override_receivable_type == target_receivable_type

        rent_log_entries = LogEntry.objects.get_for_object(rent)
        assert len(rent_log_entries) == 2  # One for creation, one for update
        rent_log_entry = rent_log_entries.first()
        assert rent_log_entry.action == LogEntry.Action.UPDATE
        rent_changes = rent_log_entry.changes
        assert [
            str(source_receivable_type.id),
            str(target_receivable_type.id),
        ] == rent_changes["override_receivable_type"]

    contracts: QuerySet[Contract] = lease.contracts.all()
    assert (
        contracts.count() == 1
    ), "There should be one contract associated with the lease."

    collaterals: QuerySet[Collateral] = contracts.first().collaterals.all()
    assert (
        collaterals.count() == 1
    ), "There should be one collateral associated with the contract."

    transfer_note = command_instance.get_service_unit_transfer_note(
        target_service_unit, source_service_unit, mock_now
    )
    for collateral in collaterals:
        assert (
            command_instance.get_service_unit_transfer_note(
                target_service_unit, source_service_unit, mock_now
            )
            in collateral.note
        )
        collateral_log_entry = LogEntry.objects.get_for_object(collateral).first()
        assert collateral_log_entry.action == LogEntry.Action.UPDATE
        collateral_changes = collateral_log_entry.changes
        assert [
            COLLATERAL_NOTES_INITIAL,
            f"{COLLATERAL_NOTES_INITIAL} - {transfer_note}",
        ] == collateral_changes["note"]

    latest_comment: Comment = lease.comments.last()
    assert latest_comment.user == transferrer_user
    assert latest_comment.lease == lease
    latest_comment_text: str = latest_comment.text
    assert latest_comment_text == transfer_note

    decision: Decision = lease.decisions.last()
    assert decision.lease == lease
    assert decision.type.kind == DecisionTypeKind.LEASE_SERVICE_UNIT_TRANSFER

    decision_log_entry = LogEntry.objects.get_for_object(decision).first()
    assert decision_log_entry.action == LogEntry.Action.CREATE
    decision_changes = decision_log_entry.changes
    assert [str(None), str(lease.id)] == decision_changes["lease"]
    assert [str(None), decision_reference_number] == decision_changes[
        "reference_number"
    ]
    assert [str(None), str(decision_maker.id)] == decision_changes["decision_maker"]
    assert [str(None), decision_date] == decision_changes["decision_date"]
    assert [str(None), decision_section] == decision_changes["section"]

    lease_custom_log_entry = LogEntry.objects.get_for_object(lease).first()
    assert lease_custom_log_entry.action == LogEntry.Action.UPDATE
    assert [
        "None",
        command_instance.get_service_unit_transfer_note(
            target_service_unit, source_service_unit, mock_now
        ),
    ] == lease_custom_log_entry.changes["service_unit_transfer"]


def test_validate_headers_correct(command_instance):
    headers = [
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
    # Should not raise
    command_instance.validate_headers(headers)


def test_validate_headers_wrong_length(command_instance):
    headers = [
        "lease_identifier",
        "target_service_unit_name",
        "target_lessor_name",
        "target_receivable_type_name",
        "target_intended_use_name",
        "transferrer_email",
        "decision_reference_number",
        "decision_maker_name",
        "decision_date",
        # Missing "decision_section"
    ]
    with pytest.raises(CommandError) as exc:
        command_instance.validate_headers(headers)
    assert "Invalid CSV headers" in str(exc.value)


def test_validate_headers_wrong_order(command_instance):
    headers = [
        "lease_identifier",
        "target_service_unit_name",
        "target_lessor_name",
        "target_receivable_type_name",
        "target_intended_use_name",
        "transferrer_email",
        "decision_reference_number",
        "decision_date",  # Should be "decision_maker_name"
        "decision_maker_name",  # Should be "decision_date"
        "decision_section",
    ]
    with pytest.raises(CommandError) as exc:
        command_instance.validate_headers(headers)
    assert "Invalid CSV headers, found 2 errors!" in str(exc.value)


def test_validate_headers_extra_column(command_instance):
    headers = [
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
        "extra_column",
    ]
    with pytest.raises(CommandError) as exc:
        command_instance.validate_headers(headers)
    assert "Invalid CSV headers, found 1 errors!" in str(exc.value)


def test_command_dry_run_skips_confirmation(command_instance, tmp_path):
    csv_file = tmp_path / "transfers.csv"
    csv_file.write_text(",".join(REQUIRED_HEADERS) + "\n")

    with (
        patch.object(command_instance, "validate_rows") as validate_rows,
        patch.object(command_instance, "perform_transfer_leases") as transfer,
        patch("builtins.input", side_effect=AssertionError("Unexpected prompt")),
    ):
        call_command(
            command_instance,
            str(csv_file),
            "--dry-run",
            output=str(tmp_path / "report.csv"),
        )

    validate_rows.assert_called_once_with([])
    transfer.assert_called_once_with([], dry_run=True)


@pytest.mark.parametrize("confirmation", ["y", "n", ""])
def test_command_requires_confirmation(command_instance, tmp_path, confirmation):
    csv_file = tmp_path / "transfers.csv"
    csv_file.write_text(",".join(REQUIRED_HEADERS) + "\n")

    with (
        patch.object(command_instance, "validate_rows"),
        patch.object(command_instance, "perform_transfer_leases") as transfer,
        patch("builtins.input", return_value=confirmation) as prompt,
    ):
        call_command(
            command_instance, str(csv_file), output=str(tmp_path / "report.csv")
        )

    prompt.assert_called_once()
    if confirmation == "y":
        transfer.assert_called_once_with([], dry_run=False)
    else:
        transfer.assert_not_called()


@pytest.mark.django_db
def test_validate_target_objects_lease_end_date(
    single_lease_transfer_setup, command_instance: Command
):
    mock_now = datetime.datetime(2025, 9, 30, 9, 30, 0, tzinfo=datetime.timezone.utc)
    (
        lease,
        target_service_unit,
        target_lessor,
        target_receivable_type,
        target_intended_use,
        _transferrer_user,
        _decision_reference_number,
        _decision_maker,
        _decision_date,
        _decision_section,
    ) = single_lease_transfer_setup

    # `end_date` in the future
    with patch("django.utils.timezone.now", return_value=mock_now):
        # Should not raise
        errors = command_instance.validate_target_objects(
            lease,
            target_service_unit,
            target_lessor,
            target_receivable_type,
            target_intended_use,
            0,
        )
    assert len(errors) == 0

    # `end_date` in the past
    lease.end_date = datetime.datetime(
        2025, 9, 29, 1, 59, 0, tzinfo=datetime.timezone.utc
    )
    lease.save()
    lease.refresh_from_db()

    with patch("django.utils.timezone.now", return_value=mock_now):
        errors = command_instance.validate_target_objects(
            lease,
            target_service_unit,
            target_lessor,
            target_receivable_type,
            target_intended_use,
            0,
        )
    assert len(errors) == 1
    assert f"Lease {lease.identifier} has ended already!" in errors[0]

    # `end_date` not set
    lease.end_date = None
    lease.save()
    lease.refresh_from_db()

    with patch("django.utils.timezone.now", return_value=mock_now):
        # Should not raise
        errors = command_instance.validate_target_objects(
            lease,
            target_service_unit,
            target_lessor,
            target_receivable_type,
            target_intended_use,
            0,
        )
    assert len(errors) == 0


@pytest.mark.django_db
def test_perform_transfer_leases(
    single_lease_transfer_setup, command_instance: Command
):
    """Test the transfer_leases method with a complete CSV row transfer."""
    mock_now = datetime.datetime(2025, 9, 30, 9, 30, 0, tzinfo=datetime.timezone.utc)
    (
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
    ) = single_lease_transfer_setup

    test_row: TransferRow = {
        "lease_identifier": lease.identifier.identifier,
        "target_service_unit_name": target_service_unit.name,
        "target_lessor_name": target_lessor.name,
        "target_receivable_type_name": target_receivable_type.name,
        "target_intended_use_name": target_intended_use.name,
        "transferrer_email": transferrer_user.email,
        "decision_reference_number": decision_reference_number,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": decision_section,
    }

    original_service_unit = lease.service_unit

    with patch("django.utils.timezone.now", return_value=mock_now):
        command_instance.perform_transfer_leases([test_row])

    # Lease was transferred
    lease.refresh_from_db()
    assert lease.service_unit == target_service_unit
    assert lease.lessor == target_lessor
    assert lease.intended_use == target_intended_use

    # Rents were updated
    for rent in lease.rents.all():
        assert rent.override_receivable_type == target_receivable_type

    # Contacts were copied to new service unit
    for tenant in lease.tenants.all():
        for contact in tenant.contacts.all():
            assert contact.service_unit == target_service_unit

    # Comment was added
    latest_comment = lease.comments.last()
    assert latest_comment.user == transferrer_user
    expected_note = command_instance.get_service_unit_transfer_note(
        target_service_unit, original_service_unit, mock_now
    )
    assert latest_comment.text == expected_note

    # Decision was created
    decision = lease.decisions.last()
    assert decision.reference_number == decision_reference_number
    assert decision.decision_maker == decision_maker
    assert decision.section == decision_section

    # Collateral notes were updated
    for contract in lease.contracts.all():
        for collateral in contract.collaterals.all():
            assert expected_note in collateral.note


@pytest.mark.django_db
def test_perform_transfer_leases_with_validation_error(
    single_lease_transfer_setup, command_instance: Command
):
    """Test that transfer_leases rolls back transaction on validation errors."""
    (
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
    ) = single_lease_transfer_setup

    # Row with invalid lease identifier
    invalid_row: TransferRow = {
        "lease_identifier": "INVALID-LEASE-ID",
        "target_service_unit_name": target_service_unit.name,
        "target_lessor_name": target_lessor.name,
        "target_receivable_type_name": target_receivable_type.name,
        "target_intended_use_name": target_intended_use.name,
        "transferrer_email": transferrer_user.email,
        "decision_reference_number": decision_reference_number,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": decision_section,
    }

    original_service_unit = lease.service_unit
    original_comment_count = lease.comments.count()
    original_decision_count = lease.decisions.count()

    with pytest.raises(CommandError) as exc_info:
        command_instance.perform_transfer_leases([invalid_row])

    assert "Could not get target objects" in str(exc_info.value)

    # Verify transaction was rolled back
    lease.refresh_from_db()
    assert lease.service_unit == original_service_unit
    assert lease.comments.count() == original_comment_count
    assert lease.decisions.count() == original_decision_count


@pytest.mark.django_db
def test_perform_transfer_leases_dry_run_rolls_back(
    single_lease_transfer_setup, command_instance: Command, caplog
):
    (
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
    ) = single_lease_transfer_setup
    row: TransferRow = {
        "lease_identifier": lease.identifier.identifier,
        "target_service_unit_name": target_service_unit.name,
        "target_lessor_name": target_lessor.name,
        "target_receivable_type_name": target_receivable_type.name,
        "target_intended_use_name": target_intended_use.name,
        "transferrer_email": transferrer_user.email,
        "decision_reference_number": decision_reference_number,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": decision_section,
    }
    original_service_unit = lease.service_unit
    contact_count = Contact.objects.count()
    comment_count = lease.comments.count()
    decision_count = lease.decisions.count()

    command_instance.perform_transfer_leases([row], dry_run=True)

    lease.refresh_from_db()
    assert lease.service_unit == original_service_unit
    assert Contact.objects.count() == contact_count
    assert lease.comments.count() == comment_count
    assert lease.decisions.count() == decision_count
    assert "copied contact" in caplog.text
    assert "1 transfer(s) simulated; all changes rolled back" in caplog.text


@pytest.mark.django_db
def test_perform_transfer_leases_rolls_back_after_partial_progress(
    single_lease_transfer_setup, command_instance: Command, caplog
):
    (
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
    ) = single_lease_transfer_setup
    row: TransferRow = {
        "lease_identifier": lease.identifier.identifier,
        "target_service_unit_name": target_service_unit.name,
        "target_lessor_name": target_lessor.name,
        "target_receivable_type_name": target_receivable_type.name,
        "target_intended_use_name": target_intended_use.name,
        "transferrer_email": transferrer_user.email,
        "decision_reference_number": decision_reference_number,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": decision_section,
    }
    original_service_unit = lease.service_unit
    invalid_row = {**row, "lease_identifier": "INVALID-LEASE-ID"}

    with pytest.raises(CommandError):
        command_instance.perform_transfer_leases([row, invalid_row])

    lease.refresh_from_db()
    assert lease.service_unit == original_service_unit
    assert "all changes were rolled back" in caplog.text
    assert "Transfer complete" not in caplog.text


@pytest.mark.django_db
def test_perform_transfer_leases_exception_handling(
    single_lease_transfer_setup, command_instance: Command
):
    """Test that unexpected exceptions are wrapped in CommandError."""
    (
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
    ) = single_lease_transfer_setup

    test_row: TransferRow = {
        "lease_identifier": lease.identifier.identifier,
        "target_service_unit_name": target_service_unit.name,
        "target_lessor_name": target_lessor.name,
        "target_receivable_type_name": target_receivable_type.name,
        "target_intended_use_name": target_intended_use.name,
        "transferrer_email": transferrer_user.email,
        "decision_reference_number": decision_reference_number,
        "decision_maker_name": decision_maker.name,
        "decision_date": decision_date,
        "decision_section": decision_section,
    }

    # Mock perform_single_transfer to raise an unexpected exception
    with patch.object(
        command_instance,
        "perform_single_transfer",
        side_effect=ValueError("Unexpected error"),
    ):
        with pytest.raises(CommandError) as exc_info:
            command_instance.perform_transfer_leases([test_row])

        assert "Transfer failed: Unexpected error" in str(exc_info.value)

    # Verify transaction was rolled back
    lease.refresh_from_db()
    assert lease.service_unit != target_service_unit  # Should not have changed
