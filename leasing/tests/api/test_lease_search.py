import datetime

import pytest
from django.contrib.gis.geos import MultiPolygon
from django.urls import reverse

from leasing.enums import AreaState, ContactType, PreparationState, TenantContactType


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["A1128-1", " A1128-1", "A1128-1 ", " A1128-1 "])
@pytest.mark.parametrize("param_name", ["search", "identifier"])
def test_search_finds_one_lease_by_full_identifier(
    django_db_setup, admin_client, lease_factory, value, param_name
):
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=29, notice_period_id=1
    )
    lease_factory(type_id=1, municipality_id=1, district_id=1, notice_period_id=1)
    assert str(lease.identifier) == "A1128-1"

    response = admin_client.get(reverse("v1:lease-list"), data={param_name: value})

    assert response.status_code == 200, "%s %s" % (
        response.status_code,
        response.data,
    )

    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == lease.id


@pytest.mark.django_db
@pytest.mark.parametrize("param_name", ["search", "identifier"])
def test_search_finds_one_lease_by_full_identifier_where_type_has_two_letters(
    django_db_setup, admin_client, lease_factory, param_name
):
    lease = lease_factory(
        type_id=33, municipality_id=1, district_id=1, notice_period_id=1
    )
    lease_factory(type_id=33, municipality_id=1, district_id=2, notice_period_id=1)
    assert str(lease.identifier) == "MA100-1"

    response = admin_client.get(reverse("v1:lease-list"), data={param_name: "MA100-1"})

    assert response.status_code == 200, "%s %s" % (
        response.status_code,
        response.data,
    )

    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == lease.id


def test_search_finds_multiple_leases_by_comma_separated_identifiers(
    admin_client,
    lease_factory,
):
    lease1 = lease_factory(
        type_id=1, municipality_id=1, district_id=29, notice_period_id=1
    )
    lease2 = lease_factory(
        type_id=1, municipality_id=1, district_id=30, notice_period_id=1
    )
    lease_factory(type_id=1, municipality_id=1, district_id=1, notice_period_id=1)
    assert str(lease1.identifier) == "A1128-1"
    assert str(lease2.identifier) == "A1129-1"

    response = admin_client.get(
        reverse("v1:lease-list"), data={"search": "A1128-1,A1129-1"}
    )

    assert response.status_code == 200, "%s %s" % (
        response.status_code,
        response.data,
    )

    assert response.data["count"] == 2
    result_ids = {result["id"] for result in response.data["results"]}
    assert result_ids == {lease1.id, lease2.id}


@pytest.mark.parametrize(
    "tenantcontact_type, tenant_activity, expected_result_count",
    [
        ("", "all", 1),
        (TenantContactType.TENANT.value, "active", 1),
        (TenantContactType.BILLING.value, "all", 0),
        ("", "past", 0),
    ],
)
@pytest.mark.django_db
def test_business_id_affects_tenantcontact_type_and_tenant_activity_filters(
    django_db_setup,
    admin_client,
    lease_factory,
    tenant_factory,
    tenant_contact_factory,
    contact_factory,
    tenantcontact_type,
    tenant_activity,
    expected_result_count,
):
    business_id = "1234567-8"
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=1, notice_period_id=1
    )
    tenant = tenant_factory(
        lease=lease,
        share_numerator=1,
        share_denominator=1,
    )
    contact = contact_factory(
        first_name="First name",
        last_name="Last name",
        business_id=business_id,
        type=ContactType.BUSINESS,
    )
    start_date = datetime.date(2000, 1, 1)
    tenant_contact_factory(
        type=TenantContactType.TENANT,
        tenant=tenant,
        contact=contact,
        start_date=start_date,
    )

    response = admin_client.get(
        reverse("v1:lease-list"),
        data={
            "business_id": business_id,
            "tenantcontact_type": tenantcontact_type,
            "tenant_activity": tenant_activity,
        },
    )

    assert response.status_code == 200
    assert response.data["count"] == expected_result_count


@pytest.mark.django_db
def test_invalid_business_id_does_not_bypass_other_search_filters(
    django_db_setup,
    admin_client,
    lease_factory,
):
    lease_factory(type_id=1, municipality_id=1, district_id=1, notice_period_id=1)

    response = admin_client.get(
        reverse("v1:lease-list"),
        data={"address": "no such address", "business_id": "invalid"},
    )
    assert response.status_code == 200
    assert response.data["count"] == 0


@pytest.mark.django_db
def test_invalid_advanced_filter_does_not_bypass_valid_search_filters(
    django_db_setup,
    admin_client,
    lease_factory,
    tenant_factory,
    tenant_contact_factory,
    contact_factory,
):
    business_id = "1234567-8"
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=1, notice_period_id=1
    )
    tenant = tenant_factory(lease=lease)
    contact = contact_factory(business_id=business_id, type=ContactType.BUSINESS)
    tenant_contact_factory(
        type=TenantContactType.TENANT,
        tenant=tenant,
        contact=contact,
        start_date=datetime.date(2000, 1, 1),
    )
    # Query with only valid filters
    response = admin_client.get(
        reverse("v1:lease-list"),
        data={
            "business_id": business_id,
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 1

    # Query with a mix of valid and invalid filters
    response = admin_client.get(
        reverse("v1:lease-list"),
        data={
            "address": "no such address",
            "business_id": business_id,
            "lessor": -1,
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 0


@pytest.mark.django_db
def test_missing_lease_area_geometry_filter(
    admin_client, lease_factory, lease_area_factory
):
    lease_in_preparation = lease_factory(start_date=datetime.date(2027, 1, 1))
    lease_area_factory(
        lease=lease_in_preparation,
        state=AreaState.IN_PREPARATION,
        geometry=MultiPolygon(),
    )

    lease_without_geometry = lease_factory(start_date=datetime.date(2027, 1, 1))
    lease_area_factory(lease=lease_without_geometry, geometry=None)

    lease_with_geometry = lease_factory(start_date=datetime.date(2027, 1, 1))
    lease_area_factory(
        lease=lease_with_geometry,
        state=AreaState.ACTIVE,
        geometry=MultiPolygon(),
    )

    response = admin_client.get(
        reverse("v1:lease-list"),
        data={"preparation_state": PreparationState.MISSING_LEASE_AREA_GEOMETRY.value},
    )

    assert response.status_code == 200
    assert response.data["count"] == 2
    assert response.data["results"][0]["id"] == lease_in_preparation.id
    assert response.data["results"][1]["id"] == lease_without_geometry.id
