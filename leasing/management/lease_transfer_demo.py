import datetime
import json

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from safedelete import HARD_DELETE

from leasing.enums import (
    CollateralType,
    ContactType,
    DecisionTypeKind,
    RentType,
    TenantContactType,
)
from leasing.models.comment import Comment, CommentTopic
from leasing.models.contact import Contact
from leasing.models.contract import Collateral, Contract, ContractType
from leasing.models.decision import Decision, DecisionMaker, DecisionType
from leasing.models.lease import (
    District,
    IntendedUse,
    Lease,
    LeaseIdentifier,
    LeaseType,
    Municipality,
)
from leasing.models.receivable_type import ReceivableType
from leasing.models.rent import Rent
from leasing.models.service_unit import ServiceUnit
from leasing.models.tenant import Tenant, TenantContact
from users.models import User

PREFIX = "Lease transfer demo"
SOURCE_ID = 1
TARGET_ID = 3
RECEIVABLE_NAME = f"{PREFIX} receivable"
INTENDED_USE_NAME = f"{PREFIX} use"
DECISION_MAKER_NAME = f"{PREFIX} decision maker"
USER_EMAIL = "lease-transfer-demo@example.invalid"
LEASE_TYPE_IDENTIFIER = "ZZTRANSFER"
MUNICIPALITY_IDENTIFIER = "987654"
DISTRICT_IDENTIFIER = "98"
LEASE_IDENTIFIERS = ("ZZTRANSFER98765498-1", "ZZTRANSFER98765498-2")


@transaction.atomic
def bootstrap():
    source = ServiceUnit.objects.filter(pk=SOURCE_ID).first()
    target = ServiceUnit.objects.filter(pk=TARGET_ID).first()
    if source is None or target is None:
        raise CommandError("Active service units 1 and 3 are required.")
    source_lessor = (
        Contact.objects.filter(service_unit=source, is_lessor=True)
        .order_by("pk")
        .first()
    )
    target_lessors = Contact.objects.filter(
        service_unit=target, is_lessor=True
    ).order_by("pk")
    target_lessor = next(
        (
            contact
            for contact in target_lessors
            if contact.name and target_lessors.filter(name=contact.name).count() == 1
        ),
        None,
    )
    if source_lessor is None or target_lessor is None:
        raise CommandError(
            "Both service units need an existing lessor; "
            "the target lessor must have a unique name."
        )
    if ServiceUnit.objects.filter(name=target.name).count() != 1:
        raise CommandError("The target service unit name must be unique.")
    if (
        LeaseType.objects.filter(identifier=LEASE_TYPE_IDENTIFIER).exists()
        or LeaseIdentifier.all_objects.filter(identifier__in=LEASE_IDENTIFIERS).exists()
        or Municipality.objects.filter(identifier=MUNICIPALITY_IDENTIFIER).exists()
        or User.objects.filter(Q(email=USER_EMAIL) | Q(username=USER_EMAIL)).exists()
        or DecisionMaker.objects.filter(name=DECISION_MAKER_NAME).exists()
        or ContractType.objects.filter(name=PREFIX).exists()
        or Contact.all_objects.filter(care_of=PREFIX).exists()
        or IntendedUse.objects.filter(
            service_unit__in=[source, target], name=INTENDED_USE_NAME
        ).exists()
        or ReceivableType.objects.filter(
            service_unit__in=[source, target], name=RECEIVABLE_NAME
        ).exists()
    ):
        raise CommandError("Demo data or conflicting identifiers already exist.")

    topic, topic_created = CommentTopic.objects.get_or_create(name="Vuokrauksen siirto")
    decision_type, decision_type_created = DecisionType.objects.get_or_create(
        name="Muu päätös", kind=DecisionTypeKind.LEASE_SERVICE_UNIT_TRANSFER
    )
    marker = {
        "marker": PREFIX,
        "created_topic_id": topic.pk if topic_created else None,
        "created_decision_type_id": decision_type.pk if decision_type_created else None,
    }
    source_use = IntendedUse.objects.create(name=INTENDED_USE_NAME, service_unit=source)
    target_use = IntendedUse.objects.create(name=INTENDED_USE_NAME, service_unit=target)
    source_receivable = ReceivableType.objects.create(
        name=RECEIVABLE_NAME, service_unit=source
    )
    target_receivable = ReceivableType.objects.create(
        name=RECEIVABLE_NAME, service_unit=target
    )
    lease_type = LeaseType.objects.create(name=PREFIX, identifier=LEASE_TYPE_IDENTIFIER)
    municipality = Municipality.objects.create(
        name=PREFIX, identifier=MUNICIPALITY_IDENTIFIER
    )
    district = District.objects.create(
        name=PREFIX, municipality=municipality, identifier=DISTRICT_IDENTIFIER
    )
    contract_type = ContractType.objects.create(name=PREFIX)
    decision_maker = DecisionMaker.objects.create(name=DECISION_MAKER_NAME)
    user = User.objects.create_user(username=USER_EMAIL, email=USER_EMAIL)
    shared_contact = Contact.objects.create(
        name=f"{PREFIX} shared company",
        business_id="1234567-8",
        type=ContactType.BUSINESS,
        service_unit=source,
        care_of=PREFIX,
        note="Source contact details",
    )
    Contact.objects.create(
        name=shared_contact.name,
        business_id=shared_contact.business_id,
        type=ContactType.BUSINESS,
        service_unit=target,
        care_of=PREFIX,
        note="Existing target details",
    )
    Contact.objects.create(
        name=shared_contact.name,
        business_id=shared_contact.business_id,
        type=ContactType.BUSINESS,
        service_unit=target,
        care_of=PREFIX,
        note="Additional target details",
    )
    archived_contact = Contact.objects.create(
        name=f"{PREFIX} historical company",
        business_id="2345678-9",
        type=ContactType.BUSINESS,
        service_unit=source,
        care_of=PREFIX,
    )
    today = timezone.localdate()
    lease_ids = []
    identifier_ids = []
    for index in range(2):
        lease = Lease.objects.create(
            type=lease_type,
            municipality=municipality,
            district=district,
            service_unit=source,
            lessor=source_lessor,
            intended_use=source_use,
        )
        Rent.objects.create(
            lease=lease, type=RentType.FIXED, override_receivable_type=source_receivable
        )
        contract = Contract.objects.create(lease=lease, type=contract_type)
        Collateral.objects.create(
            contract=contract,
            type=CollateralType.OTHER,
            note="Original collateral note",
        )
        tenant = Tenant.objects.create(
            lease=lease, share_numerator=1, share_denominator=1
        )
        TenantContact.objects.create(
            tenant=tenant,
            contact=shared_contact,
            type=TenantContactType.TENANT,
            start_date=today - datetime.timedelta(days=365),
        )
        if index == 0:
            historical_tenant = Tenant.objects.create(
                lease=lease, share_numerator=1, share_denominator=1
            )
            TenantContact.objects.create(
                tenant=historical_tenant,
                contact=archived_contact,
                type=TenantContactType.TENANT,
                start_date=today - datetime.timedelta(days=730),
                end_date=today - datetime.timedelta(days=1),
            )
        if lease.identifier.identifier != LEASE_IDENTIFIERS[index]:
            raise CommandError(
                "Unexpected demo lease identifier; bootstrap rolled back."
            )
        lease_ids.append(lease.pk)
        identifier_ids.append(lease.identifier_id)

    marker.update(
        {
            "target_id": target.pk,
            "lease_ids": lease_ids,
            "identifier_ids": identifier_ids,
            "intended_use_ids": [source_use.pk, target_use.pk],
            "receivable_type_ids": [source_receivable.pk, target_receivable.pk],
            "contract_type_id": contract_type.pk,
            "decision_maker_id": decision_maker.pk,
            "user_id": user.pk,
            "district_id": district.pk,
            "municipality_id": municipality.pk,
            "lease_type_id": lease_type.pk,
        }
    )
    manifest_lease = Lease.objects.get(pk=lease_ids[0])
    manifest_lease.intended_use_note = json.dumps(marker)
    manifest_lease.save(update_fields=["intended_use_note"])
    return target.name, target_lessor.name


def _get_owned_demo_data():
    manifest_lease = Lease.all_objects.filter(
        identifier__identifier=LEASE_IDENTIFIERS[0],
        type__identifier=LEASE_TYPE_IDENTIFIER,
    ).first()
    if manifest_lease is None:
        raise CommandError("Demo ownership manifest lease not found.")
    try:
        marker = json.loads(manifest_lease.intended_use_note or "")
    except (TypeError, ValueError) as error:
        raise CommandError("Demo ownership marker is missing or invalid.") from error
    if not isinstance(marker, dict) or marker.get("marker") != PREFIX:
        raise CommandError("Demo ownership marker is missing or invalid.")
    if marker.get("target_id") != TARGET_ID:
        raise CommandError("Demo ownership marker has an unexpected target.")
    required_keys = {
        "lease_ids",
        "identifier_ids",
        "intended_use_ids",
        "receivable_type_ids",
        "contract_type_id",
        "decision_maker_id",
        "user_id",
        "district_id",
        "municipality_id",
        "lease_type_id",
    }
    if not required_keys.issubset(marker):
        raise CommandError("Demo ownership marker is incomplete.")
    return marker


@transaction.atomic
def cleanup():
    marker = _get_owned_demo_data()
    unit_ids = [SOURCE_ID, TARGET_ID]
    leases = Lease.all_objects.filter(pk__in=marker["lease_ids"])
    contacts = Contact.all_objects.filter(service_unit_id__in=unit_ids, care_of=PREFIX)
    models_and_objects = [
        (TenantContact, TenantContact.all_objects.filter(tenant__lease__in=leases)),
        (Tenant, Tenant.all_objects.filter(lease__in=leases)),
        (Collateral, Collateral.objects.filter(contract__lease__in=leases)),
        (Contract, Contract.all_objects.filter(lease__in=leases)),
        (Rent, Rent.all_objects.filter(lease__in=leases)),
        (Comment, Comment.all_objects.filter(lease__in=leases)),
        (Decision, Decision.all_objects.filter(lease__in=leases)),
        (Lease, leases),
        (
            LeaseIdentifier,
            LeaseIdentifier.all_objects.filter(pk__in=marker["identifier_ids"]),
        ),
        (Contact, contacts),
    ]
    audit_objects = []
    for model, objects in models_and_objects:
        object_ids = list(objects.values_list("pk", flat=True))
        audit_objects.append((model, object_ids))
        if hasattr(model, "all_objects"):
            objects.delete(force_policy=HARD_DELETE)
        else:
            objects.delete()

    for model, object_ids in audit_objects:
        content_type = ContentType.objects.get_for_model(model)
        LogEntry.objects.filter(
            content_type=content_type, object_pk__in=[str(pk) for pk in object_ids]
        ).delete()

    IntendedUse.objects.filter(pk__in=marker["intended_use_ids"]).delete()
    ReceivableType.objects.filter(pk__in=marker["receivable_type_ids"]).delete()
    ContractType.objects.filter(pk=marker["contract_type_id"]).delete()
    DecisionMaker.objects.filter(pk=marker["decision_maker_id"]).delete()
    User.objects.filter(pk=marker["user_id"]).delete()
    District.objects.filter(pk=marker["district_id"]).delete()
    Municipality.objects.filter(pk=marker["municipality_id"]).delete()
    LeaseType.objects.filter(pk=marker["lease_type_id"]).delete()

    topic_id = marker.get("created_topic_id")
    if topic_id and not Comment.all_objects.filter(topic_id=topic_id).exists():
        CommentTopic.objects.filter(pk=topic_id, name="Vuokrauksen siirto").delete()
    decision_type_id = marker.get("created_decision_type_id")
    if (
        decision_type_id
        and not Decision.all_objects.filter(type_id=decision_type_id).exists()
    ):
        DecisionType.objects.filter(
            pk=decision_type_id,
            name="Muu päätös",
            kind=DecisionTypeKind.LEASE_SERVICE_UNIT_TRANSFER,
        ).delete()
