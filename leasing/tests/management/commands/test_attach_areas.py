import datetime
import logging
from io import StringIO
from typing import Callable

import pytest
from django.core.management import call_command
from django.utils import timezone

from leasing.enums import AreaState, AreaType, PlanUnitStatus, PlotType
from leasing.importer.area_source_enums import (
    PlanUnitSourceState,
    PlanUnitSourceType,
    PlotDivisionSourceState,
)
from leasing.management.commands.attach_areas import get_lease_areas_by_identifier
from leasing.models import LeaseArea, PlanUnit, Plot
from leasing.models.area import Area
from leasing.models.lease import Lease


@pytest.mark.django_db
def test_attach_areas_to_lease_areas(
    lease_area_factory: Callable[..., LeaseArea],
    plan_unit_factory: Callable[..., PlanUnit],
    plot_factory: Callable[..., Plot],
    area_with_intersects_test_data,
    lease_test_data,
):
    """Imported spatial data replaces stale derived data, not contract data."""

    area: Area = area_with_intersects_test_data["area"]
    intersect_areas: list[Area] = area_with_intersects_test_data["intersect_areas"]

    real_property_area = next(
        intersect_area
        for intersect_area in intersect_areas
        if intersect_area.external_id == "13985"
    )

    plan_unit_area = next(
        intersect_area
        for intersect_area in intersect_areas
        if intersect_area.external_id == "23061"
    )

    plot_division_area = next(
        intersect_area
        for intersect_area in intersect_areas
        if intersect_area.external_id == "1974"
    )

    area_float_value_as_string = "1234.75"

    plan_unit_area.metadata["plot_division_identifier"] = plot_division_area.identifier
    for imported_area in (real_property_area, plan_unit_area):
        imported_area.metadata["area"] = area_float_value_as_string
        imported_area.save(update_fields=["metadata"])

    lease: Lease = lease_test_data["lease"]

    lease_area = lease_area_factory(
        lease=lease,
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )

    contract_plan_unit = plan_unit_factory(
        identifier="PU1", area=1000, lease_area=lease_area, in_contract=True
    )

    extra_plot = plot_factory(
        identifier="PLOT_EXTRA",
        area=1000,
        type=PlotType.REAL_PROPERTY,
        lease_area=lease_area,
    )
    extra_plan_unit = plan_unit_factory(
        identifier="PLAN_UNIT_EXTRA", area=1000, lease_area=lease_area
    )

    call_command("attach_areas", stdout=StringIO())

    lease_area = LeaseArea.objects.get(identifier=area.get_land_identifier())
    assert area.geometry == lease_area.geometry
    assert lease_area.state == AreaState.ACTIVE

    # Intersecting real property data becomes the lease area's derived plot.
    derived_plots = Plot.objects.filter(lease_area=lease_area, in_contract=False)
    assert derived_plots.count() == 1
    plot = derived_plots.get()
    assert plot.identifier == real_property_area.get_denormalized_identifier()
    assert plot.type == PlotType[real_property_area.type.value.upper()]
    assert plot.is_master is True
    assert plot.area == int(float(area_float_value_as_string))
    plot_intersection = real_property_area.geometry & area.geometry
    plot_intersection.transform(3879)
    assert plot.section_area == int(plot_intersection.area)
    assert plot.geometry == real_property_area.geometry
    assert (
        plot.registration_date.isoformat()
        == real_property_area.metadata["registration_date"]
    )
    assert plot.repeal_date == real_property_area.metadata["repeal_date"]

    # Plan units also carry domain data from their related plot division and plan.
    derived_plan_units = PlanUnit.objects.filter(
        lease_area=lease_area, in_contract=False
    )
    assert derived_plan_units.count() == 1
    plan_unit = derived_plan_units.get()
    assert plan_unit.identifier == plan_unit_area.get_denormalized_identifier()
    assert plan_unit.is_master is True
    assert plan_unit.area == int(float(area_float_value_as_string))
    plan_unit_intersection = plan_unit_area.geometry & area.geometry
    plan_unit_intersection.transform(3879)
    assert plan_unit.section_area == int(plan_unit_intersection.area)
    assert plan_unit.geometry == plan_unit_area.geometry
    assert plan_unit.plot_division_identifier == plot_division_area.identifier
    assert (
        plan_unit.plot_division_date_of_approval.isoformat()
        == plot_division_area.metadata["date_of_approval"]
    )
    assert (
        plan_unit.plot_division_effective_date
        == plot_division_area.metadata["effective_date"]
    )
    assert (
        plan_unit.plot_division_state.name == plot_division_area.metadata["state_name"]
    )
    assert (
        plan_unit.detailed_plan_identifier
        == plan_unit_area.metadata["detailed_plan_identifier"]
    )
    assert plan_unit.plan_unit_type.name == plan_unit_area.metadata["type_name"]
    assert plan_unit.plan_unit_state.name == plan_unit_area.metadata["state_name"]
    assert plan_unit.plan_unit_type.name == PlanUnitSourceType.PLOT_REGISTER_PLOT
    assert plan_unit.plan_unit_state.name == PlanUnitSourceState.EFFECTIVE
    assert (
        plan_unit.plot_division_state.name == PlotDivisionSourceState.PARTIALLY_REPEALED
    )
    assert plan_unit.plan_unit_status == PlanUnitStatus.PRESENT
    assert (
        plan_unit.plan_unit_intended_use.name
        == plan_unit_area.metadata["intended_use_name"]
    )

    # Contract data is authoritative; only stale derived records are removed.
    assert PlanUnit.objects.filter(pk=contract_plan_unit.pk, in_contract=True).exists()
    assert not Plot.objects.filter(pk=extra_plot.pk).exists()
    assert not PlanUnit.objects.filter(pk=extra_plan_unit.pk).exists()


@pytest.mark.django_db
def test_attach_plan_unit_preserves_unknown_source_values(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
):
    area: Area = area_with_intersects_test_data["area"]
    lease_area = lease_area_factory(
        lease=lease_test_data["lease"],
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )
    imported_plan_unit = next(
        candidate
        for candidate in area_with_intersects_test_data["intersect_areas"]
        if candidate.type == AreaType.PLAN_UNIT
    )
    plot_division = next(
        candidate
        for candidate in area_with_intersects_test_data["intersect_areas"]
        if candidate.type == AreaType.PLOT_DIVISION
    )
    imported_plan_unit.metadata.update(
        type_name="Future plan unit type",
        state_name="Future plan unit state",
        plot_division_identifier=plot_division.identifier,
    )
    imported_plan_unit.save(update_fields=["metadata"])
    plot_division.metadata["state_name"] = "Future division state"
    plot_division.save(update_fields=["metadata"])

    call_command("attach_areas", stdout=StringIO())

    plan_unit = lease_area.plan_units.get(in_contract=False)
    assert plan_unit.plan_unit_type.name == "Future plan unit type"
    assert plan_unit.plan_unit_state.name == "Future plan unit state"
    assert plan_unit.plot_division_state.name == "Future division state"


@pytest.mark.django_db
@pytest.mark.parametrize("identifier", [None, "", "missing"])
def test_attach_plan_unit_without_plot_division_identifier(
    identifier,
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
    monkeypatch,
):
    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    imported_plan_unit = next(
        candidate
        for candidate in area_with_intersects_test_data["intersect_areas"]
        if candidate.type == AreaType.PLAN_UNIT
    )
    lease_area = lease_area_factory(
        lease=lease, identifier=area.get_land_identifier(), area=1000, section_area=1000
    )

    imported_plan_unit.metadata["plot_division_identifier"] = "2009"
    imported_plan_unit.save(update_fields=["metadata"])
    call_command("attach_areas", stdout=StringIO())
    plan_unit = lease_area.plan_units.get(in_contract=False)
    assert plan_unit.plot_division_identifier is not None

    if identifier == "missing":
        del imported_plan_unit.metadata["plot_division_identifier"]
    else:
        imported_plan_unit.metadata["plot_division_identifier"] = identifier
    imported_plan_unit.save(update_fields=["metadata"])
    with monkeypatch.context() as lookup:
        lookup.setattr(
            "leasing.management.commands.attach_areas.get_most_overlapping_plot_division",
            lambda _: pytest.fail("Unexpected plot division geometry lookup"),
        )
        call_command("attach_areas", stdout=StringIO())
        call_command("attach_areas", stdout=StringIO())

    updated = lease_area.plan_units.get(in_contract=False)
    assert updated.pk == plan_unit.pk
    assert updated.geometry == imported_plan_unit.geometry
    assert updated.plot_division_identifier is None
    assert updated.plot_division_date_of_approval is None
    assert updated.plot_division_effective_date is None
    assert updated.plot_division_state is None


@pytest.mark.django_db
def test_attach_plan_unit_without_overlapping_plot_division(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
    caplog,
):
    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    lease_area = lease_area_factory(
        lease=lease, identifier=area.get_land_identifier(), area=1000, section_area=1000
    )
    imported_plan_unit = next(
        candidate
        for candidate in area_with_intersects_test_data["intersect_areas"]
        if candidate.type == AreaType.PLAN_UNIT
    )
    imported_plan_unit.metadata["plot_division_identifier"] = "2009"
    imported_plan_unit.save(update_fields=["metadata"])
    Area.objects.filter(type=AreaType.PLOT_DIVISION).delete()

    with caplog.at_level(
        logging.DEBUG, logger="leasing.management.commands.attach_areas"
    ):
        call_command("attach_areas", stdout=StringIO(), verbosity=2)

    plan_unit = lease_area.plan_units.get(in_contract=False)
    assert plan_unit.plot_division_identifier is None
    assert plan_unit.plot_division_state is None
    assert (
        "leasing.management.commands.attach_areas",
        logging.DEBUG,
        f"No overlapping plot division found for imported plan unit #{imported_plan_unit.pk}",
    ) in caplog.record_tuples


@pytest.mark.django_db
def test_attach_areas_preserves_contract_items(
    lease_area_factory: Callable[..., LeaseArea],
    plan_unit_factory: Callable[..., PlanUnit],
    plot_factory: Callable[..., Plot],
    area_with_intersects_test_data,
    lease_test_data,
):
    """Imported data must not remove plots or plan units recorded in a contract."""
    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    lease_area = lease_area_factory(
        lease=lease,
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )
    contract_plot = plot_factory(
        identifier="PLOT_IN_CONTRACT",
        area=1000,
        type=PlotType.REAL_PROPERTY,
        lease_area=lease_area,
        in_contract=True,
    )
    contract_plan_unit = plan_unit_factory(
        identifier="PLAN_UNIT_IN_CONTRACT",
        area=1000,
        lease_area=lease_area,
        in_contract=True,
    )

    call_command("attach_areas", stdout=StringIO())

    assert Plot.objects.filter(pk=contract_plot.pk).exists()
    assert PlanUnit.objects.filter(pk=contract_plan_unit.pk).exists()


@pytest.mark.django_db
def test_attach_areas_ignores_candidates_without_area_metadata(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
):
    """Malformed real properties without area metadata must not be imported."""
    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    lease_area = lease_area_factory(
        lease=lease,
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )
    area_without_area_metadata = next(
        intersect_area
        for intersect_area in area_with_intersects_test_data["intersect_areas"]
        if intersect_area.external_id == "13986"
    )
    assert area_without_area_metadata.type == AreaType.REAL_PROPERTY
    assert area_without_area_metadata.metadata.get("area") is None
    ignored_plot_identifier = area_without_area_metadata.get_denormalized_identifier()

    call_command("attach_areas", stdout=StringIO())

    assert not lease_area.plots.filter(identifier=ignored_plot_identifier).exists()


@pytest.mark.django_db
def test_attach_areas_reuses_derived_records_on_repeated_run(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
):
    """No new plots or plan units should be created on repeated runs."""
    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    lease_area = lease_area_factory(
        lease=lease,
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )

    call_command("attach_areas", stdout=StringIO())
    plot_id = lease_area.plots.get(in_contract=False).pk
    plan_unit_id = lease_area.plan_units.get(in_contract=False).pk

    call_command("attach_areas", stdout=StringIO())

    assert list(
        lease_area.plots.filter(in_contract=False).values_list("pk", flat=True)
    ) == [plot_id]
    assert list(
        lease_area.plan_units.filter(in_contract=False).values_list("pk", flat=True)
    ) == [plan_unit_id]


@pytest.mark.django_db
def test_attach_areas_leaves_lease_area_without_imported_area_unchanged(
    plot_factory: Callable[..., Plot],
    lease_test_data,
):
    """A lease area outside the import has no authoritative replacement data."""
    lease_area: LeaseArea = lease_test_data["lease_area"]
    existing_plot = plot_factory(
        identifier="EXISTING_PLOT",
        area=1000,
        type=PlotType.REAL_PROPERTY,
        lease_area=lease_area,
    )

    call_command("attach_areas", stdout=StringIO())

    lease_area.refresh_from_db()
    assert lease_area.geometry is None
    assert Plot.objects.filter(pk=existing_plot.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("days_until_start", "initial_state", "archived", "deleted", "expected_state"),
    [
        (-1, AreaState.IN_PREPARATION, False, False, AreaState.ACTIVE),
        (0, AreaState.IN_PREPARATION, False, False, AreaState.ACTIVE),
        (1, AreaState.IN_PREPARATION, False, False, AreaState.IN_PREPARATION),
        (None, AreaState.IN_PREPARATION, False, False, AreaState.IN_PREPARATION),
        (0, AreaState.ENDED, False, False, AreaState.ENDED),
        (0, AreaState.IN_PREPARATION, True, False, AreaState.IN_PREPARATION),
        (0, AreaState.IN_PREPARATION, False, True, AreaState.IN_PREPARATION),
    ],
)
def test_attach_areas_activates_started_draft_lease_areas(
    lease_test_data, days_until_start, initial_state, archived, deleted, expected_state
):
    lease = lease_test_data["lease"]
    lease.start_date = (
        timezone.localdate() + datetime.timedelta(days=days_until_start)
        if days_until_start is not None
        else None
    )
    lease.save()
    lease_area = lease_test_data["lease_area"]
    lease_area.state = initial_state
    lease_area.archived_at = timezone.now() if archived else None
    lease_area.save()
    if deleted:
        lease_area.delete()

    call_command("attach_areas", stdout=StringIO())

    lease_area.refresh_from_db()
    assert lease_area.state == expected_state


@pytest.mark.django_db
def test_attach_areas_does_not_activate_areas_of_deleted_leases(lease_test_data):
    lease = lease_test_data["lease"]
    lease.start_date = timezone.localdate()
    lease.save()
    lease_area = lease_test_data["lease_area"]
    lease_area.state = AreaState.IN_PREPARATION
    lease_area.save()
    lease.delete()

    call_command("attach_areas", stdout=StringIO())

    lease_area.refresh_from_db()
    assert lease_area.state == AreaState.IN_PREPARATION


@pytest.mark.django_db
def test_attach_areas_activates_draft_after_each_import(
    lease_area_factory, area_test_data, lease_test_data
):
    lease = lease_test_data["lease"]
    lease.start_date = timezone.localdate()
    lease.save()
    imported_area = area_test_data["area"]
    imported_area.metadata["state_name"] = "VALMISTEILLA"
    imported_area.save(update_fields=["metadata"])
    lease_area = lease_area_factory(
        lease=lease,
        identifier=imported_area.get_land_identifier(),
        state=AreaState.IN_PREPARATION,
    )

    for _ in range(2):
        call_command("attach_areas", stdout=StringIO())
        lease_area.refresh_from_db()
        assert lease_area.state == AreaState.ACTIVE


@pytest.mark.django_db
def test_attach_areas_prefers_active_lease_area_over_archived_duplicate(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
):
    """If both an archived and unarchived lease area exist with the same
    identifier in the same lease, only update the active lease area."""
    area: Area = area_with_intersects_test_data["area"]
    lease: Lease = lease_test_data["lease"]
    identifier = area.get_land_identifier()
    shared_values = {
        "lease": lease,
        "identifier": identifier,
        "area": 1000,
        "section_area": 1000,
    }
    archived_lease_area = lease_area_factory(
        **shared_values, archived_at=timezone.now()
    )
    active_lease_area = lease_area_factory(**shared_values, archived_at=None)

    call_command("attach_areas", stdout=StringIO())

    archived_lease_area.refresh_from_db()
    active_lease_area.refresh_from_db()
    assert archived_lease_area.geometry is None
    assert active_lease_area.geometry == area.geometry


@pytest.mark.django_db
def test_get_lease_areas_by_identifier_reports_duplicate_active_identifiers(
    lease_area_factory: Callable[..., LeaseArea],
    area_with_intersects_test_data,
    lease_test_data,
    monkeypatch,
):
    lease: Lease = lease_test_data["lease"]
    identifier = area_with_intersects_test_data["area"].get_land_identifier()
    first_lease_area = lease_area_factory(
        lease=lease, identifier=identifier, archived_at=None
    )
    second_lease_area = lease_area_factory(
        lease=lease, identifier=identifier, archived_at=None
    )
    captured_errors: list[str] = []
    monkeypatch.setattr(
        "leasing.management.commands.attach_areas.LOG.error",
        captured_errors.append,
    )

    lease_areas = get_lease_areas_by_identifier(lease)

    assert lease_areas[first_lease_area.get_normalized_identifier()] == first_lease_area
    assert len(captured_errors) == 1
    assert "multiple active lease areas" in captured_errors[0]
    assert f"#{first_lease_area.pk}" in captured_errors[0]
    assert f"#{second_lease_area.pk}" in captured_errors[0]


@pytest.mark.django_db
def test_plan_unit_timestamps_change_only_when_imported_data_changes(
    lease_area_factory: Callable[..., LeaseArea],
    plan_unit_factory: Callable[..., PlanUnit],
    area_with_intersects_test_data,
    lease_test_data,
    monkeypatch,
):
    """A no-op import must not make a plan unit appear newly synchronized."""

    lease: Lease = lease_test_data["lease"]
    area: Area = area_with_intersects_test_data["area"]
    imported_plan_unit_area = next(
        intersect_area
        for intersect_area in area_with_intersects_test_data["intersect_areas"]
        if intersect_area.metadata.get("plan_unit_identifier")
    )
    imported_plan_unit_identifier = (
        imported_plan_unit_area.get_denormalized_identifier()
    )

    lease_area = lease_area_factory(
        lease=lease,
        identifier=area.get_land_identifier(),
        area=1000,
        section_area=1000,
    )

    plan_unit = plan_unit_factory(
        area=1000,
        identifier=imported_plan_unit_identifier,
        in_contract=False,
        lease_area=lease_area,
        is_master=True,
    )

    call_command("attach_areas", stdout=StringIO())

    result_plan_unit = lease_area.plan_units.get(id=plan_unit.id)
    assert result_plan_unit.modified_at > plan_unit.modified_at

    plan_unit.refresh_from_db()

    monkeypatch.setattr(
        "leasing.models.PlanUnit.tracker.tracker_class.changed", lambda x: {}
    )

    call_command("attach_areas", stdout=StringIO())

    result_plan_unit = lease_area.plan_units.get(id=plan_unit.id)
    assert result_plan_unit.master_timestamp == plan_unit.master_timestamp
