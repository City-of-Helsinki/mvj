import pytest

from leasing.enums import AreaState
from leasing.serializers.land_area import LeaseAreaSuccinctWithGeometryListSerializer


@pytest.mark.django_db
def test_succinct_lease_area_list_excludes_in_preparation_areas(lease_area_factory):
    preparation_area = lease_area_factory(state=AreaState.IN_PREPARATION)
    active_area = lease_area_factory(
        lease=preparation_area.lease, state=AreaState.ACTIVE
    )

    serializer = LeaseAreaSuccinctWithGeometryListSerializer(
        active_area.lease.lease_areas.all(), many=True
    )

    assert serializer.data == [
        {
            "id": active_area.id,
            "identifier": active_area.identifier,
            "geometry": None,
            "archived_at": None,
        }
    ]
