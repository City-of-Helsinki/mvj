from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework import status

from landuse.models.agreement import (
    AgreementAddress,
    AgreementPreparer,
    AuthorizedSignatory,
    DetailedPlan,
    District,
    LandUseAgreement,
)
from landuse.models.compensation import LandPolicyProgram, LandUseCompensation
from landuse.models.party import AgreementParty, ContactPerson
from landuse.models.site import AgreementSite, SiteIntendedUse, SiteTenureType
from landuse.permissions import tab_permission
from utils.enums import AuthGroupId as AG

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("admin_client")]


@pytest.fixture(autouse=True)
def enable_landuse_api(settings):
    settings.FLAG_LANDUSE_API_ENABLED = True


def summary_payload(**overrides):
    payload = {
        "is_promotion_area": False,
        "status": "",
        "estimated_presentation_year": None,
        "estimated_payment_year": None,
        "includes_housing_obligations": False,
        "obligations_deadline": None,
        "authorized_signatory": None,
        "addresses": [],
        "preparers": [],
        "detailed_plan": None,
        "detailed_plan_sites": [],
    }
    return {**payload, **overrides}


@pytest.mark.parametrize(
    "role",
    [
        AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
        AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA,
        AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
    ],
)
@pytest.mark.parametrize(
    "tab,editors",
    [
        (
            "parties",
            [
                AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA,
                AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
            ],
        ),
        (
            "sites",
            [AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA, AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA],
        ),
        (
            "compensation",
            [AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA, AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA],
        ),
        (
            "decisions",
            [
                AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
            ],
        ),
        (
            "contracts",
            [
                AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_SOPIMUSVALMISTELIJA,
                AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA,
            ],
        ),
        (
            "payment-schedules",
            [AG.MAANKAYTTOSOPIMUSTEN_VALMISTELIJA, AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA],
        ),
        (
            "invoices",
            [AG.MAANKAYTTOSOPIMUSTEN_LASKUTTAJA, AG.MAANKAYTTOSOPIMUSTEN_PAAKAYTTAJA],
        ),
    ],
)
def test_tab_role_matrix(client, tab_role_user, role, tab, editors, rf):
    user = tab_role_user(role)
    client.force_login(user)
    agreement = LandUseAgreement.objects.create(identifier="M-ROLE")
    url = reverse(f"v1:landuse:agreement-{tab}", args=(agreement.pk,))
    assert client.get(url).status_code == status.HTTP_200_OK
    if tab == "invoices":
        request = rf.put(url)
        request.user = user
        assert tab_permission("invoices")().has_permission(request, None) == (
            role in editors
        )
        return
    payload = {} if tab == "compensation" else []
    response = client.put(url, payload, content_type="application/json")
    assert response.status_code == (
        status.HTTP_200_OK if role in editors else status.HTTP_403_FORBIDDEN
    )
    if tab == "compensation" and role not in editors:
        assert not LandUseCompensation.objects.filter(agreement=agreement).exists()


def test_agreement_permission_does_not_authorize_tab(client, user_factory):
    user = user_factory(is_superuser=False)
    user.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="landuse",
            codename__in=["view_landuseagreement", "change_landuseagreement"],
        )
    )
    client.force_login(user)
    agreement = LandUseAgreement.objects.create(identifier="M-DENIED")
    party = AgreementParty.objects.create(agreement=agreement, name="Original")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    assert client.get(url).status_code == status.HTTP_403_FORBIDDEN
    response = client.put(
        url, [{"id": party.pk, "name": "Changed"}], content_type="application/json"
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    party.refresh_from_db()
    assert party.name == "Original"


def test_tab_permission_does_not_require_agreement_permission(client, user_factory):
    user = user_factory(is_superuser=False)
    user.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="landuse",
            codename__in=["view_tab_parties", "change_tab_parties"],
        )
    )
    client.force_login(user)
    agreement = LandUseAgreement.objects.create(identifier="M-INDEPENDENT")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    assert client.get(url).status_code == status.HTTP_200_OK
    assert (
        client.put(url, [{"name": "New"}], content_type="application/json").status_code
        == status.HTTP_200_OK
    )
    assert (
        client.get(
            reverse("v1:landuse:agreement-summary", args=(agreement.pk,))
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )


@pytest.mark.parametrize(
    "permissions", [[], ["change_tab_compensation"], ["change_tab_sites"]]
)
def test_combined_compensation_write_requires_both_tabs(
    client, user_factory, permissions
):
    user = user_factory(is_superuser=False)
    user.user_permissions.set(
        Permission.objects.filter(
            content_type__app_label="landuse", codename__in=permissions
        )
    )
    client.force_login(user)
    agreement = LandUseAgreement.objects.create(identifier="M-COMBINED-DENIED")
    response = client.put(
        reverse("v1:landuse:agreement-compensation-with-sites", args=(agreement.pk,)),
        {"compensation": {}, "sites": []},
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert not LandUseCompensation.objects.filter(agreement=agreement).exists()


@pytest.mark.parametrize(
    "method,action,permission,expected",
    [
        ("get", "list", "view", status.HTTP_200_OK),
        ("get", "summary", "view", status.HTTP_200_OK),
        ("get", "collaterals", "view", status.HTTP_200_OK),
        ("post", "list", "add", status.HTTP_201_CREATED),
        ("put", "summary", "change", status.HTTP_200_OK),
        ("put", "collaterals", "change", status.HTTP_200_OK),
    ],
)
def test_agreement_crud_keeps_standard_permissions(
    client, user_factory, method, action, permission, expected
):
    user = user_factory(is_superuser=False)
    client.force_login(user)
    district = District.objects.create(name="District", identifier="07")
    agreement = LandUseAgreement.objects.create(
        identifier="M-STANDARD", district=district
    )
    url = reverse(
        f"v1:landuse:agreement-{action}",
        args=() if action == "list" else (agreement.pk,),
    )
    payload = {"identifier": "M-STANDARD", "district": district.pk}
    if action == "collaterals":
        payload = {"collateral_multiplier": "1.25"}
    elif action == "summary":
        payload = summary_payload(status="draft")
    request = getattr(client, method)
    request_data = None if method == "get" else payload
    assert (
        request(url, request_data, content_type="application/json").status_code
        == status.HTTP_403_FORBIDDEN
    )
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="landuse", codename=f"{permission}_landuseagreement"
        )
    )
    assert (
        request(url, request_data, content_type="application/json").status_code
        == expected
    )


@pytest.mark.parametrize(
    "tab",
    [
        "parties",
        "sites",
        "compensation",
        "decisions",
        "contracts",
        "payment-schedules",
        "invoices",
    ],
)
def test_tab_requires_authentication(client, tab):
    client.logout()
    agreement = LandUseAgreement.objects.create(identifier="M-ANONYMOUS")
    url = reverse(f"v1:landuse:agreement-{tab}", args=(agreement.pk,))
    assert client.get(url).status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize(
    "language,country", [("fi", "FI"), ("sv", "SE"), ("en", "DE"), ("", "")]
)
def test_party_and_alternate_recipient_codes_round_trip(
    admin_client, language, country
):
    agreement = LandUseAgreement.objects.create(identifier="M-CODES")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    response = admin_client.put(
        url,
        [
            {
                "party_type": "company",
                "language": language,
                "country": country,
                "invoice_recipient": {
                    "party_type": "person",
                    "language": language,
                    "country": country,
                },
            }
        ],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    saved = response.json()[0]
    assert saved["language"] == language
    assert saved["country"] == country
    assert saved["invoice_recipient"]["language"] == language
    assert saved["invoice_recipient"]["country"] == country
    response = admin_client.put(url, response.json(), content_type="application/json")
    assert response.status_code == status.HTTP_200_OK


@pytest.mark.parametrize("field,value", [("language", "suomi"), ("country", "Suomi")])
@pytest.mark.parametrize("alternate", [False, True])
def test_party_codes_reject_labels(admin_client, field, value, alternate):
    agreement = LandUseAgreement.objects.create(identifier="M-INVALID-CODES")
    details = {field: value}
    payload = {"invoice_recipient": details} if alternate else details
    response = admin_client.put(
        reverse("v1:landuse:agreement-parties", args=(agreement.pk,)),
        [payload],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not agreement.parties.exists()


def test_agreement_list_includes_searchable_projections_and_status_label(
    admin_client,
):
    plan = DetailedPlan.objects.create(plan_number="12345")
    agreement = LandUseAgreement.objects.create(
        identifier="M-LIST",
        detailed_plan=plan,
        is_promotion_area=True,
        status="in_progress",
    )
    AgreementParty.objects.create(agreement=agreement, name="List party")
    AgreementSite.objects.create(agreement=agreement, identifier="List site")

    response = admin_client.get(reverse("v1:landuse:agreement-list"))

    assert response.status_code == status.HTTP_200_OK
    listed = response.json()["results"][0]
    assert listed["party"] == "List party"
    assert listed["zoning_plan_number"] == "12345"
    assert listed["site"] == "List site"
    assert listed["is_promotion_area"] is True
    assert listed["status"] == "in_progress"
    assert listed["status_label"] == "Vireillä"


@pytest.mark.parametrize("district_identifier", ["7", "07"])
@pytest.mark.parametrize(
    "identifiers,leasing_max_sequence,expected",
    [
        ([], 0, "MA107-1"),
        (["MA107-9", "MA107-10", "MA108-999"], 5, "MA107-11"),
        (["MA107-126", "MA107-42"], 100, "MA107-127"),
        (["MA107-", "MA107-invalid", "MA107-12-extra"], 0, "MA107-1"),
        (["MA107-0009", "MA107-2"], 0, "MA107-10"),
        ([], 42, "MA107-43"),
        (["MA107-9", "MA107-10"], 126, "MA107-127"),
        (["MA107-42"], 42, "MA107-43"),
    ],
)
def test_get_next_identifier(
    district_identifier, identifiers, leasing_max_sequence, expected
):
    for identifier in identifiers:
        LandUseAgreement.objects.create(identifier=identifier)

    with patch("leasing.models.LeaseIdentifier.objects.filter") as leasing_filter:
        leasing_aggregate = (
            leasing_filter.return_value.annotate.return_value.filter.return_value.aggregate
        )
        leasing_aggregate.return_value = {"max_sequence": leasing_max_sequence}

        assert LandUseAgreement.get_next_identifier(district_identifier) == expected

    leasing_filter.assert_called_once_with(identifier__startswith="MA107-")
    leasing_aggregate.assert_called_once()


def test_agreement_model_generates_identifier_and_preserves_imports_and_updates():
    district = District.objects.create(name="District", identifier="07")
    first = LandUseAgreement.objects.create(district=district)
    assert first.identifier == "MA107-1"

    LandUseAgreement.objects.create(identifier="MA107-42", district=district)
    agreement = LandUseAgreement(district=district)
    agreement.save()
    agreement.refresh_from_db()
    assert agreement.identifier == "MA107-43"

    imported = LandUseAgreement.objects.create(identifier="MA107-12", district=district)
    imported.refresh_from_db()
    assert imported.identifier == "MA107-12"

    first.status = "in_progress"
    first.save()
    first.refresh_from_db()
    assert first.identifier == "MA107-1"
    assert LandUseAgreement.objects.create(district=district).identifier == "MA107-44"


def test_agreement_model_requires_district_to_generate_identifier():
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError) as error:
        LandUseAgreement.objects.create()

    assert "district" in error.value.message_dict
    assert not LandUseAgreement.objects.exists()


@pytest.mark.parametrize("payload", [{}, {"district": None}])
def test_agreement_creation_requires_district(admin_client, payload):
    response = admin_client.post(
        reverse("v1:landuse:agreement-list"),
        payload,
        content_type="application/json",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "district" in response.json()
    assert not LandUseAgreement.objects.exists()


def test_agreement_creation_uses_official_district_identifier(admin_client):
    district = District.objects.create(name="District", identifier="07")
    LandUseAgreement.objects.create(identifier="MA107-2", district=district)

    response = admin_client.post(
        reverse("v1:landuse:agreement-list"),
        {"district": district.pk, "identifier": "MA199-999"},
        content_type="application/json",
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert response.json()["identifier"] == "MA107-3"


def test_referenced_decision_removal_is_a_conflict_and_rolls_back(admin_client):
    from landuse.models.contract import Contract
    from landuse.models.decision import Decision

    agreement = LandUseAgreement.objects.create(identifier="M-CONFLICT")
    retained = Decision.objects.create(agreement=agreement, title="Original")
    removed = Decision.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement, decision=removed)
    response = admin_client.put(
        reverse("v1:landuse:agreement-decisions", args=(agreement.pk,)),
        [{"id": retained.pk, "title": "Changed"}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "referenced_decisions"
    retained.refresh_from_db()
    assert retained.title == "Original"
    assert Decision.objects.filter(pk=removed.pk).exists()
    assert Contract.objects.filter(pk=contract.pk).exists()


def test_referenced_party_removal_is_a_conflict(admin_client):
    from landuse.models.contract import Contract
    from landuse.models.payment_schedule import PaymentSchedule

    agreement = LandUseAgreement.objects.create(identifier="M-CONFLICT")
    party = AgreementParty.objects.create(agreement=agreement, name="Retained")
    contract = Contract.objects.create(agreement=agreement)
    PaymentSchedule.objects.create(
        agreement=agreement, recipient_party=party, contract=contract
    )
    response = admin_client.put(
        reverse("v1:landuse:agreement-parties", args=(agreement.pk,)),
        [],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "referenced_parties"
    assert AgreementParty.objects.filter(pk=party.pk).exists()


def test_invoice_party_removal_rolls_back_retained_party_edits(admin_client):
    from landuse.models.invoice import Invoice

    agreement = LandUseAgreement.objects.create(identifier="M-INVOICE-CONFLICT")
    retained = AgreementParty.objects.create(agreement=agreement, name="Original")
    removed = AgreementParty.objects.create(agreement=agreement)
    Invoice.objects.create(
        agreement=agreement,
        recipient_party=removed,
        installment_sequence_number=1,
        due_date=date(2026, 1, 1),
    )
    response = admin_client.put(
        reverse("v1:landuse:agreement-parties", args=(agreement.pk,)),
        [{"id": retained.pk, "name": "Changed"}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    retained.refresh_from_db()
    assert retained.name == "Original"
    assert AgreementParty.objects.filter(pk=removed.pk).exists()


def test_contract_change_decision_removal_is_blocked(admin_client):
    from landuse.models.contract import Contract, ContractChange
    from landuse.models.decision import Decision

    agreement = LandUseAgreement.objects.create(identifier="M-CHANGE-CONFLICT")
    decision = Decision.objects.create(agreement=agreement)
    contract = Contract.objects.create(agreement=agreement)
    change = ContractChange.objects.create(contract=contract, decision=decision)
    response = admin_client.put(
        reverse("v1:landuse:agreement-decisions", args=(agreement.pk,)),
        [],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert ContractChange.objects.filter(pk=change.pk).exists()


def test_contracts_replace_nested_contract_changes_and_collaterals(admin_client):
    from landuse.models.contract import OtherCollateral
    from landuse.models.decision import Decision

    agreement = LandUseAgreement.objects.create(identifier="M-CONTRACT-WRITE")
    party = AgreementParty.objects.create(agreement=agreement, name="Party")
    decision = Decision.objects.create(agreement=agreement, title="Decision")
    url = reverse("v1:landuse:agreement-contracts", args=(agreement.pk,))
    payload = [
        {
            "contract_number": "C-1",
            "title": "Contract",
            "contract_type": "other",
            "decision": decision.pk,
            "contract_changes": [{"contract_number": "C-1A", "decision": decision.pk}],
            "other_collaterals": [
                {
                    "parties": [party.pk],
                    "pledgor_name": "Guarantor",
                }
            ],
        }
    ]

    response = admin_client.put(url, payload, content_type="application/json")

    assert response.status_code == status.HTTP_200_OK
    saved = response.json()[0]
    collateral = saved["other_collaterals"][0]
    assert saved["contract_changes"][0]["contract_number"] == "C-1A"
    assert collateral["parties"] == [party.pk]
    response = admin_client.put(
        url,
        [
            {
                **payload[0],
                "id": saved["id"],
                "title": "Updated contract",
                "contract_changes": [
                    {
                        "id": saved["contract_changes"][0]["id"],
                        "contract_number": "C-1B",
                    }
                ],
                "other_collaterals": [{"id": collateral["id"]}],
            }
        ],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["title"] == "Updated contract"
    assert OtherCollateral.objects.get(pk=collateral["id"]).contract_id == saved["id"]


def test_payment_schedules_replace_nested_rows_and_reject_foreign_contract(
    admin_client,
):
    from landuse.models.contract import Contract

    agreement = LandUseAgreement.objects.create(identifier="M-SCHEDULE-WRITE")
    party = AgreementParty.objects.create(agreement=agreement, name="Recipient")
    contract = Contract.objects.create(agreement=agreement)
    foreign_agreement = LandUseAgreement.objects.create(identifier="M-FOREIGN")
    foreign_contract = Contract.objects.create(agreement=foreign_agreement)
    url = reverse("v1:landuse:agreement-payment-schedules", args=(agreement.pk,))
    payload = [
        {
            "recipient_party": party.pk,
            "contract": contract.pk,
            "installments": [
                {
                    "installment_sequence_number": 1,
                    "installment_count_total": 99,
                    "items": [
                        {
                            "item_type": "land_use_compensation",
                            "amount": "10.00",
                        }
                    ],
                }
            ],
        }
    ]

    response = admin_client.put(url, payload, content_type="application/json")

    assert response.status_code == status.HTTP_200_OK
    saved = response.json()[0]
    assert saved["installments"][0]["installment_count_total"] == 1
    assert saved["installments"][0]["items"][0]["amount"] == "10.00"
    response = admin_client.put(
        url,
        [{**payload[0], "contract": foreign_contract.pk}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert agreement.payment_schedules.count() == 1


@pytest.mark.parametrize("schedule_status", ["approved", "pending_approval"])
def test_can_add_schedule_while_retaining_locked_schedule(
    admin_client, schedule_status
):
    from landuse.models.contract import Contract
    from landuse.models.payment_schedule import PaymentSchedule

    agreement = LandUseAgreement.objects.create(identifier="M-LOCKED-SCHEDULE")
    party = AgreementParty.objects.create(agreement=agreement, name="Recipient")
    contract = Contract.objects.create(agreement=agreement)
    locked = PaymentSchedule.objects.create(
        agreement=agreement,
        recipient_party=party,
        contract=contract,
        status=schedule_status,
    )
    original_modified_at = locked.modified_at
    url = reverse("v1:landuse:agreement-payment-schedules", args=(agreement.pk,))
    new_schedule = {
        "recipient_party": party.pk,
        "contract": contract.pk,
        "installments": [
            {
                "installment_sequence_number": 1,
                "installment_count_total": 1,
                "items": [],
            }
        ],
    }

    response = admin_client.put(url, [new_schedule], content_type="application/json")

    assert response.status_code == status.HTTP_200_OK
    assert agreement.payment_schedules.count() == 2
    locked.refresh_from_db()
    assert locked.status == schedule_status
    assert locked.modified_at == original_modified_at
    created = agreement.payment_schedules.exclude(pk=locked.pk).get()
    assert created.status == "draft"

    response = admin_client.put(
        url,
        [{**new_schedule, "id": locked.pk}, {**new_schedule, "id": created.pk}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    editable_payload = {
        **new_schedule,
        "id": created.pk,
        "installments": [
            {
                **new_schedule["installments"][0],
                "id": created.installments.get().pk,
            }
        ],
    }
    response = admin_client.put(
        url, [editable_payload], content_type="application/json"
    )
    assert response.status_code == status.HTTP_200_OK
    assert agreement.payment_schedules.count() == 2
    response = admin_client.put(url, [], content_type="application/json")
    assert response.status_code == status.HTTP_200_OK
    locked.refresh_from_db()
    assert locked.modified_at == original_modified_at
    assert agreement.payment_schedules.count() == 1


def test_unchanged_contact_persons_keep_their_primary_key(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="M-KEEP-CONTACTS")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    payload = [
        {
            "party_type": "company",
            "name": "Party",
            "contact_persons": [{"name": "Alice", "phone": "1", "email": "a@x.fi"}],
        }
    ]
    first = admin_client.put(url, payload, content_type="application/json").json()
    contact_pk = ContactPerson.objects.get(agreement_party_id=first[0]["id"]).pk

    response = admin_client.put(url, first, content_type="application/json")

    assert response.status_code == status.HTTP_200_OK
    assert ContactPerson.objects.get(agreement_party_id=first[0]["id"]).pk == contact_pk


def test_parties_put_persists_cleared_text_fields(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="M-CLEAR-PARTY")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    payload = [
        {
            "party_type": "company",
            "name": "Party",
            "phone": "123",
            "contact_persons": [{"name": "Contact", "phone": "456"}],
            "billing_details": {
                "ovt_code": "ovt",
                "sap_customer_number": "sap",
                "customer_reference": "ref",
            },
            "invoice_recipient": {"party_type": "company", "name": "Recipient"},
        }
    ]
    response = admin_client.put(url, payload, content_type="application/json")
    assert response.status_code == status.HTTP_200_OK
    party = response.json()[0]
    party["phone"] = ""
    party["contact_persons"][0]["phone"] = ""
    party["billing_details"]["sap_customer_number"] = ""
    party["invoice_recipient"]["name"] = ""

    response = admin_client.put(url, [party], content_type="application/json")
    assert response.status_code == status.HTTP_200_OK
    saved = admin_client.get(url).json()["results"][0]
    assert saved["phone"] == ""
    assert saved["contact_persons"][0]["phone"] == ""
    assert saved["billing_details"]["sap_customer_number"] == ""
    assert saved["billing_details"]["ovt_code"] == "ovt"
    assert saved["invoice_recipient"]["name"] == ""


def test_other_tabs_persist_cleared_text_fields(admin_client):
    from landuse.models.contract import Contract, ContractChange
    from landuse.models.decision import Decision, DecisionCondition

    agreement = LandUseAgreement.objects.create(identifier="M-CLEAR-TABS")
    decision = Decision.objects.create(
        agreement=agreement, title="Title", diary_number="Diary", note="Note"
    )
    DecisionCondition.objects.create(decision=decision, note="Condition")
    contract = Contract.objects.create(
        agreement=agreement,
        title="Title",
        contract_number="Contract",
        executor="Executor",
        signing_note="Note",
    )
    change = ContractChange.objects.create(
        contract=contract,
        contract_number="Change",
        executor="Executor",
        description="Note",
    )
    LandUseCompensation.objects.create(
        agreement=agreement,
        land_compensation_description="Land",
        other_compensation_description="Other",
    )
    site = AgreementSite.objects.create(agreement=agreement, identifier="Site")
    tenure_type = SiteTenureType.objects.create(name="Tenure")
    site.tenure_types.add(tenure_type)

    decision_url = reverse("v1:landuse:agreement-decisions", args=(agreement.pk,))
    response = admin_client.put(
        decision_url,
        [
            {
                "id": decision.pk,
                "title": "",
                "diary_number": "",
                "note": "",
                "conditions": [{"note": ""}],
            }
        ],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    saved_decision = admin_client.get(decision_url).json()["results"][0]
    assert [saved_decision[key] for key in ("title", "diary_number", "note")] == [
        ""
    ] * 3
    assert saved_decision["conditions"][0]["note"] == ""

    contract_url = reverse("v1:landuse:agreement-contracts", args=(agreement.pk,))
    response = admin_client.put(
        contract_url,
        [
            {
                "id": contract.pk,
                "title": "",
                "contract_number": "",
                "executor": "",
                "signing_note": "",
                "contract_changes": [
                    {
                        "id": change.pk,
                        "contract_number": "",
                        "executor": "",
                        "description": "",
                    }
                ],
            }
        ],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    saved_contract = admin_client.get(contract_url).json()["results"][0]
    assert [
        saved_contract[key]
        for key in ("title", "contract_number", "executor", "signing_note")
    ] == [""] * 4
    assert [
        saved_contract["contract_changes"][0][key]
        for key in ("contract_number", "executor", "description")
    ] == [""] * 3

    response = admin_client.put(
        reverse("v1:landuse:agreement-compensation-with-sites", args=(agreement.pk,)),
        {
            "compensation": {
                "land_compensation_description": "",
                "other_compensation_description": "",
            },
            "sites": [
                {"id": site.pk, "identifier": "", "tenure_types": [tenure_type.pk]}
            ],
        },
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK, response.json()
    agreement.compensation.refresh_from_db()
    site.refresh_from_db()
    assert agreement.compensation.land_compensation_description == ""
    assert agreement.compensation.other_compensation_description == ""
    assert site.identifier == ""


def test_changed_contact_person_keeps_its_id(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="M-CHANGE-CONTACTS")
    url = reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    first = admin_client.put(
        url,
        [
            {
                "party_type": "company",
                "name": "Party",
                "contact_persons": [{"name": "Alice"}],
            }
        ],
        content_type="application/json",
    ).json()
    contact_pk = first[0]["contact_persons"][0]["id"]
    first[0]["contact_persons"][0]["name"] = "Alicia"

    response = admin_client.put(url, first, content_type="application/json")

    assert response.status_code == status.HTTP_200_OK
    contact = ContactPerson.objects.get(agreement_party_id=first[0]["id"])
    assert contact.pk == contact_pk
    assert contact.name == "Alicia"


def _put_contract(admin_client, agreement, contract, collaterals_by_key):
    return admin_client.put(
        reverse("v1:landuse:agreement-contracts", args=(agreement.pk,)),
        [{"id": contract.pk, "contract_number": "C-COLL", **collaterals_by_key}],
        content_type="application/json",
    )


def test_legacy_flat_collaterals_key_is_rejected(admin_client):
    from landuse.models.contract import Contract, OtherCollateral

    agreement = LandUseAgreement.objects.create(identifier="M-COLL-LEGACY")
    contract = Contract.objects.create(agreement=agreement)
    collateral = OtherCollateral.objects.create(
        contract=contract, collateral_type="other"
    )

    response = _put_contract(
        admin_client,
        agreement,
        contract,
        {"collaterals": [{"collateral_type": "other"}]},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert OtherCollateral.objects.filter(pk=collateral.pk).exists()


def test_collateral_id_from_another_contract_is_rejected(admin_client):
    from landuse.models.contract import Contract, OtherCollateral

    agreement = LandUseAgreement.objects.create(identifier="M-COLL-FOREIGN")
    contract = Contract.objects.create(agreement=agreement)
    other_contract = Contract.objects.create(agreement=agreement)
    foreign = OtherCollateral.objects.create(
        contract=other_contract, collateral_type="other"
    )

    response = _put_contract(
        admin_client,
        agreement,
        contract,
        {"other_collaterals": [{"id": foreign.pk}]},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert OtherCollateral.objects.filter(pk=foreign.pk).exists()


def test_invalid_collateral_party_rolls_back_whole_contract_write(admin_client):
    from landuse.models.contract import Contract, OtherCollateral

    agreement = LandUseAgreement.objects.create(identifier="M-COLL-ROLLBACK")
    contract = Contract.objects.create(agreement=agreement)
    kept = OtherCollateral.objects.create(
        contract=contract, collateral_type="other", pledgor_name="Original"
    )
    foreign_party = AgreementParty.objects.create(
        agreement=LandUseAgreement.objects.create(identifier="M-COLL-FOREIGN-PARTY"),
        name="Foreign",
    )

    response = _put_contract(
        admin_client,
        agreement,
        contract,
        {
            "other_collaterals": [
                {"id": kept.pk, "pledgor_name": "Changed"},
                {"parties": [foreign_party.pk]},
            ]
        },
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    kept.refresh_from_db()
    assert kept.pledgor_name == "Original"
    assert OtherCollateral.objects.filter(contract=contract).count() == 1


def test_property_identifiers_rejected_for_facility_target(admin_client):
    from landuse.models.contract import Contract, MortgageDeedCollateral

    agreement = LandUseAgreement.objects.create(identifier="M-COLL-FACILITY")
    contract = Contract.objects.create(agreement=agreement)

    response = _put_contract(
        admin_client,
        agreement,
        contract,
        {
            "mortgage_document_collaterals": [
                {
                    "target": MortgageDeedCollateral.CollateralTarget.FACILITY,
                    "property_identifiers": ["123-456"],
                }
            ]
        },
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not MortgageDeedCollateral.objects.filter(contract=contract).exists()


def test_fields_not_applicable_to_collateral_type_are_rejected(admin_client):
    from landuse.models.contract import Contract

    agreement = LandUseAgreement.objects.create(identifier="M-COLL-FIELDS")
    contract = Contract.objects.create(agreement=agreement)

    response = _put_contract(
        admin_client,
        agreement,
        contract,
        {"financial_guarantee_collaterals": [{"document_type": "WRONG_TYPE"}]},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert (
        "document_type" in response.json()["0"]["financial_guarantee_collaterals"]["0"]
    )


@pytest.mark.parametrize("resource", ["parties", "decisions"])
def test_unreferenced_rows_can_be_removed(admin_client, resource):
    from landuse.models.decision import Decision

    agreement = LandUseAgreement.objects.create(identifier="M-REMOVE")
    model = AgreementParty if resource == "parties" else Decision
    model.objects.create(agreement=agreement)
    response = admin_client.put(
        reverse(f"v1:landuse:agreement-{resource}", args=(agreement.pk,)),
        [],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert not model.objects.filter(agreement=agreement).exists()


@pytest.mark.parametrize("designation", ["sr1", "sr2", "sr3", None, ""])
def test_site_preservation_selection_and_clearing(admin_client, designation):
    agreement = LandUseAgreement.objects.create(identifier="M-PRESERVATION")
    tenure_type = SiteTenureType.objects.create(name="Rental")
    url = reverse("v1:landuse:agreement-sites", args=(agreement.pk,))
    response = admin_client.put(
        url,
        [{"tenure_types": [tenure_type.pk], "preservation_designation": designation}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["preservation_designation"] == designation
    response = admin_client.put(
        url,
        [
            {
                "id": response.json()[0]["id"],
                "tenure_types": [tenure_type.pk],
                "preservation_designation": None,
            }
        ],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["preservation_designation"] is None
    response = admin_client.put(
        url,
        [{"tenure_types": [tenure_type.pk], "preservation_designation": "-"}],
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_agreement_list_uses_compact_representation(admin_client):
    district = District.objects.create(name="Kallio", identifier="11")
    agreement = LandUseAgreement.objects.create(identifier="MA123-1", district=district)

    response = admin_client.get(reverse("v1:landuse:agreement-list"))

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["results"][0]["id"] == agreement.pk
    assert response.json()["results"][0]["district"] == {
        "id": district.pk,
        "name": "Kallio",
        "identifier": "11",
    }
    assert "collateral_multiplier" not in response.json()["results"][0]


def test_detailed_plan_list_is_paginated(admin_client):
    for index in range(101):
        DetailedPlan.objects.create(plan_number=str(index))

    response = admin_client.get(reverse("v1:landuse:detailed-plan-list"))

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["count"] == 101
    assert len(response.json()["results"]) == 100
    assert response.json()["next"] is not None


def test_agreement_and_parties_are_separate_documents(admin_client):
    agreement = LandUseAgreement.objects.create(
        identifier="MA123-1", detailed_plan_sites=["91-10-100-1"]
    )
    AgreementAddress.objects.create(
        agreement=agreement,
        street_address="Testikatu 1",
        postal_code="00100",
        city="Helsinki",
    )
    party = AgreementParty.objects.create(agreement=agreement, name="Test Oy")
    ContactPerson.objects.create(agreement_party=party, name="Test Person")

    agreement_response = admin_client.get(
        reverse("v1:landuse:agreement-summary", args=(agreement.pk,))
    )
    parties_response = admin_client.get(
        reverse("v1:landuse:agreement-parties", args=(agreement.pk,))
    )

    assert agreement_response.status_code == status.HTTP_200_OK
    assert agreement_response.json()["addresses"][0]["street_address"] == "Testikatu 1"
    assert agreement_response.json()["detailed_plan_sites"] == ["91-10-100-1"]
    assert parties_response.status_code == status.HTTP_200_OK
    assert parties_response.json()["count"] == 1
    assert parties_response.json()["results"][0]["name"] == "Test Oy"
    assert (
        parties_response.json()["results"][0]["contact_persons"][0]["name"]
        == "Test Person"
    )


def test_agreement_updates_detailed_plan_sites(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")

    response = admin_client.put(
        reverse("v1:landuse:agreement-summary", args=(agreement.pk,)),
        summary_payload(detailed_plan_sites=["91-10-100-1", "91-10-100-2"]),
        content_type="application/json",
    )

    agreement.refresh_from_db()
    assert response.status_code == status.HTTP_200_OK
    assert agreement.detailed_plan_sites == ["91-10-100-1", "91-10-100-2"]


def test_agreement_updates_summary_relations(admin_client, django_user_model):
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    signatory = AuthorizedSignatory.objects.create(name="Signatory")
    preparer = django_user_model.objects.create(
        username="summary-preparer", first_name="Anna", email="anna@example.com"
    )
    AgreementAddress.objects.create(
        agreement=agreement, street_address="Old", postal_code="00100", city="Helsinki"
    )
    AgreementPreparer.objects.create(agreement=agreement, preparer=preparer)
    url = reverse("v1:landuse:agreement-summary", args=(agreement.pk,))

    response = admin_client.put(
        url,
        summary_payload(
            authorized_signatory=signatory.pk,
            addresses=[
                {"street_address": "New", "postal_code": "00200", "city": "Helsinki"}
            ],
            preparers=[{"preparer": preparer.pk}],
        ),
        content_type="application/json",
    )

    assert response.status_code == status.HTTP_200_OK
    agreement.refresh_from_db()
    assert agreement.authorized_signatory_id == signatory.pk
    assert list(agreement.addresses.values_list("street_address", flat=True)) == ["New"]
    assert list(agreement.preparers.values_list("preparer_id", flat=True)) == [
        preparer.pk
    ]

    result = response.json()
    assert result == admin_client.get(url).json()
    assert result["authorized_signatory"]["id"] == signatory.pk
    assert result["addresses"][0]["street_address"] == "New"
    assert result["preparers"][0]["preparer"] == preparer.pk
    assert result["preparers"][0]["preparer_name"] == "Anna"
    assert result["preparers"][0]["preparer_email"] == "anna@example.com"

    response = admin_client.put(
        url,
        summary_payload(addresses=[], preparers=[{"preparer": 0}]),
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert agreement.addresses.count() == 1
    assert agreement.preparers.count() == 1

    response = admin_client.put(
        url,
        summary_payload(
            status="draft",
            addresses=[
                {"street_address": "New", "postal_code": "00200", "city": "Helsinki"}
            ],
            preparers=[{"preparer": preparer.pk}],
        ),
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert agreement.addresses.count() == 1
    assert agreement.preparers.count() == 1

    response = admin_client.put(
        url,
        summary_payload(authorized_signatory=None, addresses=[], preparers=[]),
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    agreement.refresh_from_db()
    assert agreement.authorized_signatory_id is None
    assert not agreement.addresses.exists()
    assert not agreement.preparers.exists()


def test_agreement_collaterals_endpoint_reads_and_updates_only_multiplier(admin_client):
    agreement = LandUseAgreement.objects.create(
        identifier="M-COLLATERALS", status="draft", collateral_multiplier="1.25"
    )
    url = reverse("v1:landuse:agreement-collaterals", args=(agreement.pk,))

    response = admin_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"collateral_multiplier": "1.25"}

    response = admin_client.put(
        url, {"collateral_multiplier": "1.50"}, content_type="application/json"
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"collateral_multiplier": "1.50"}
    agreement.refresh_from_db()
    assert agreement.collateral_multiplier == Decimal("1.50")
    assert agreement.status == "draft"

    response = admin_client.put(
        url, {"collateral_multiplier": None}, content_type="application/json"
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"collateral_multiplier": None}
    agreement.refresh_from_db()
    assert agreement.collateral_multiplier is None

    response = admin_client.put(url, {}, content_type="application/json")
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    response = admin_client.put(
        url, {"collateral_multiplier": "invalid"}, content_type="application/json"
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    agreement.refresh_from_db()
    assert agreement.collateral_multiplier is None


def test_summary_put_replaces_summary_and_preserves_collateral_fields(admin_client):
    agreement = LandUseAgreement.objects.create(
        identifier="M-PARTIAL", status="draft", collateral_multiplier="1.25"
    )
    summary_url = reverse("v1:landuse:agreement-summary", args=(agreement.pk,))
    collateral_url = reverse("v1:landuse:agreement-collaterals", args=(agreement.pk,))

    response = admin_client.put(
        summary_url, {"status": "in_progress"}, content_type="application/json"
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST

    response = admin_client.patch(
        summary_url,
        summary_payload(status="in_progress"),
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED

    response = admin_client.put(
        summary_url,
        summary_payload(status="in_progress"),
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "in_progress"
    assert response.json() == admin_client.get(summary_url).json()
    agreement.refresh_from_db()
    assert agreement.collateral_multiplier == Decimal("1.25")

    response = admin_client.put(
        collateral_url,
        {"collateral_multiplier": "1.50"},
        content_type="application/json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["collateral_multiplier"] == "1.50"
    agreement.refresh_from_db()
    assert agreement.status == "in_progress"


def test_agreement_detail_route_is_not_exposed(admin_client):
    district = District.objects.create(name="District", identifier="07")
    agreement = LandUseAgreement.objects.create(identifier="M-ROOT", district=district)
    url = f"{reverse('v1:landuse:agreement-list')}{agreement.pk}/"

    assert admin_client.get(url).status_code == status.HTTP_404_NOT_FOUND
    assert (
        admin_client.patch(
            url, {"status": "draft"}, content_type="application/json"
        ).status_code
        == status.HTTP_404_NOT_FOUND
    )


def test_compensation_and_sites_accept_related_object_ids(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="MA123-1")
    land_policy_program = LandPolicyProgram.objects.create(name="MAPO2")
    intended_use = SiteIntendedUse.objects.create(name="Residential")
    tenure_type = SiteTenureType.objects.create(name="Rental")

    compensation_response = admin_client.put(
        reverse("v1:landuse:agreement-compensation", args=(agreement.pk,)),
        {
            "land_policy_program": land_policy_program.pk,
            "land_policy_program_discount_percentage": "25",
        },
        content_type="application/json",
    )
    sites_response = admin_client.put(
        reverse("v1:landuse:agreement-sites", args=(agreement.pk,)),
        [
            {
                "identifier": "91-10-100-1",
                "intended_use": intended_use.pk,
                "tenure_types": [tenure_type.pk],
            }
        ],
        content_type="application/json",
    )

    assert compensation_response.status_code == status.HTTP_200_OK
    assert compensation_response.json()["land_policy_program"] == {
        "id": land_policy_program.pk,
        "name": "MAPO2",
        "default_discount_percentage": None,
    }
    assert sites_response.status_code == status.HTTP_200_OK
    assert sites_response.json()[0]["intended_use"] == {
        "id": intended_use.pk,
        "name": "Residential",
    }
    assert sites_response.json()[0]["tenure_types"] == [
        {"id": tenure_type.pk, "name": "Rental"}
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {
            "compensation": {"monetary_compensation": "200.00"},
            "sites": [{"intended_use": 999999, "tenure_types": []}],
        },
        {
            "compensation": {"land_policy_program": 999999},
            "sites": [
                {
                    "identifier": "New site",
                    "intended_use": None,
                    "tenure_types": [],
                }
            ],
        },
    ],
)
def test_compensation_with_sites_rejects_partial_writes(admin_client, payload):
    agreement = LandUseAgreement.objects.create(identifier="M-ATOMIC")
    LandUseCompensation.objects.create(
        agreement=agreement, monetary_compensation="100.00"
    )
    AgreementSite.objects.create(agreement=agreement, identifier="Existing site")

    response = admin_client.put(
        reverse("v1:landuse:agreement-compensation-with-sites", args=(agreement.pk,)),
        payload,
        content_type="application/json",
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    agreement.refresh_from_db()
    assert agreement.compensation.monetary_compensation == 100
    assert list(agreement.compensation_sites.values_list("identifier", flat=True)) == [
        "Existing site"
    ]


def test_compensation_with_sites_saves_both_resources(admin_client):
    agreement = LandUseAgreement.objects.create(identifier="M-ATOMIC-SUCCESS")
    intended_use = SiteIntendedUse.objects.create(name="Residential")
    tenure_type = SiteTenureType.objects.create(name="Rental")

    response = admin_client.put(
        reverse("v1:landuse:agreement-compensation-with-sites", args=(agreement.pk,)),
        {
            "compensation": {"monetary_compensation": "200.00"},
            "sites": [
                {
                    "identifier": "New site",
                    "intended_use": intended_use.pk,
                    "tenure_types": [tenure_type.pk],
                }
            ],
        },
        content_type="application/json",
    )

    assert response.status_code == status.HTTP_200_OK
    agreement.refresh_from_db()
    assert agreement.compensation.monetary_compensation == 200
    assert response.json()["sites"][0]["intended_use"]["id"] == intended_use.pk
    assert response.json()["sites"][0]["tenure_types"] == [
        {"id": tenure_type.pk, "name": "Rental"}
    ]
