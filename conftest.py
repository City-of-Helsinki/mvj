import datetime
from typing import Callable
from unittest.mock import patch

import pytest
from django.utils import timezone
from pytest_factoryboy import register

from batchrun.tests.factories import (
    CommandFactory,
    JobFactory,
    JobRunFactory,
    JobRunLogFactory,
)
from file_operations.tests.factories import FileScanStatusFactory
from leasing.enums import (
    ContactType,
    TenantContactType,
)
from leasing.models.contact import Contact
from leasing.models.land_area import LeaseArea, LeaseAreaAddress
from leasing.models.lease import Lease
from leasing.models.tenant import Tenant, TenantContact
from leasing.tests.factories import (
    CollectionLetterFactory,
    ContactFactory,
    CustomDetailedPlanFactory,
    DecisionFactory,
    DecisionTypeFactory,
    DistrictFactory,
    InfillDevelopmentCompensationFactory,
    InfillDevelopmentCompensationLeaseFactory,
    InspectionFactory,
    IntendedUseFactory,
    InvoiceFactory,
    InvoiceRowFactory,
    LeaseAreaAddressFactory,
    LeaseAreaFactory,
    LeaseFactory,
    LeaseTypeFactory,
    LeaseWithGeneratedServiceUnitFactory,
    MunicipalityFactory,
    PlanUnitFactory,
    PlanUnitIntendedUseFactory,
    ReceivableTypeFactory,
    RentIntendedUseFactory,
    ServiceUnitFactory,
    TenantContactFactory,
    TenantFactory,
)
from users.tests.factories import GroupFactory, UserFactory

register(CollectionLetterFactory)
register(CommandFactory)
register(ContactFactory)
register(CustomDetailedPlanFactory)
register(DecisionFactory)
register(DecisionTypeFactory)
register(DistrictFactory)
register(FileScanStatusFactory)
register(GroupFactory)
register(InfillDevelopmentCompensationFactory)
register(InfillDevelopmentCompensationLeaseFactory)
register(InspectionFactory)
register(IntendedUseFactory)
register(InvoiceFactory)
register(InvoiceRowFactory)
register(JobFactory)
register(JobRunFactory)
register(JobRunLogFactory)
register(LeaseAreaAddressFactory)
register(LeaseAreaFactory)
register(LeaseFactory)
register(LeaseTypeFactory)
register(LeaseWithGeneratedServiceUnitFactory)
register(MunicipalityFactory)
register(PlanUnitFactory)
register(PlanUnitIntendedUseFactory)
register(ReceivableTypeFactory)
register(RentIntendedUseFactory)
register(ServiceUnitFactory)
register(TenantContactFactory)
register(TenantFactory)
register(UserFactory)


@pytest.fixture()
def admin_client(db, admin_user):
    """A Django test client logged in as an admin user.

    Copied from pytest-django and added the default ServiceUnit to admin_users
    service units."""
    from django.test.client import Client

    from leasing.models import ServiceUnit

    try:
        admin_user.service_units.set([ServiceUnit.objects.get(pk=1)])
    except ServiceUnit.DoesNotExist:
        service_unit = ServiceUnitFactory()
        admin_user.service_units.set([service_unit])

    client = Client()
    client.login(username=admin_user.username, password="password")
    return client


@pytest.fixture
def lease_test_data(
    lease_factory: Callable[..., Lease],
    contact_factory: Callable[..., Contact],
    tenant_factory: Callable[..., Tenant],
    tenant_contact_factory: Callable[..., TenantContact],
    lease_area_factory: Callable[..., LeaseArea],
    lease_area_address_factory: Callable[..., LeaseAreaAddress],
):
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=29, notice_period_id=1
    )

    contacts = [
        contact_factory(
            first_name="Lessor First name",
            last_name="Lessor Last name",
            is_lessor=True,
            type=ContactType.PERSON,
        )
    ]
    for i in range(4):
        contacts.append(
            contact_factory(
                first_name="First name " + str(i),
                last_name="Last name " + str(i),
                type=ContactType.PERSON,
            )
        )

    tenant1 = tenant_factory(lease=lease, share_numerator=1, share_denominator=2)
    tenant2 = tenant_factory(lease=lease, share_numerator=1, share_denominator=2)

    tenants = [tenant1, tenant2]

    tenantcontacts = [
        tenant_contact_factory(
            type=TenantContactType.TENANT,
            tenant=tenant1,
            contact=contacts[1],
            start_date=timezone.datetime(year=2019, month=2, day=28),
        ),
        tenant_contact_factory(
            type=TenantContactType.TENANT,
            tenant=tenant2,
            contact=contacts[2],
            start_date=timezone.datetime(year=2019, month=2, day=28),
        ),
        tenant_contact_factory(
            type=TenantContactType.CONTACT,
            tenant=tenant2,
            contact=contacts[3],
            start_date=timezone.datetime(year=2019, month=2, day=28),
        ),
        tenant_contact_factory(
            type=TenantContactType.TENANT,
            tenant=tenant2,
            contact=contacts[4],
            start_date=timezone.datetime(year=2019, month=3, day=1)
            + datetime.timedelta(days=30),  # Future tenant
        ),
    ]

    lease.tenants.set(tenants)
    lease_area = lease_area_factory(
        lease=lease,
        identifier="12345",
        area=1000,
        section_area=1000,
    )

    lease_area_address_factory(lease_area=lease_area, address="Test street 1")
    lease_area_address_factory(
        lease_area=lease_area, address="Primary street 1", is_primary=True
    )

    return {
        "lease": lease,
        "lease_area": lease_area,
        "tenants": tenants,
        "tenantcontacts": tenantcontacts,
    }


@pytest.fixture
def mock_sftp():
    from paramiko import HostKeys
    from paramiko_mock import ParamikoMockEnviron, SSHClientMock

    # Setup mock host
    ParamikoMockEnviron().add_responses_for_host(
        host="localhost",
        port=22,
        responses={},
        username="test",
        password="test",
    )

    class MockSFTPClient:
        """Mock SFTP client used in tests to simulate SFTP interactions without
        performing any real network or file transfer operations."""

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return None

        def put(self, localpath, remotepath):
            pass

        def close(self):
            pass

    class MockSSHClient(SSHClientMock):

        def open_sftp(self):
            return MockSFTPClient()

    with patch("paramiko.SSHClient", new=MockSSHClient), patch(
        "paramiko.rsakey.RSAKey", return_value="somekey"
    ), patch("paramiko.SSHClient.get_host_keys", return_value=HostKeys()):
        yield
