from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.db.models import Union
from django.db.models import DurationField, Q, QuerySet
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from enumfields.drf import EnumField, EnumSupportSerializerMixin
from rest_framework import serializers

from field_permissions.serializers import FieldPermissionsSerializerMixin
from leasing.enums import LeaseRelationType, TenantContactType
from leasing.models import (
    AreaNote,
    BasisOfRent,
    EmailLog,
    InfillDevelopmentCompensation,
    RelatedLease,
    ReservationProcedure,
    ServiceUnit,
    TenantContact,
)
from leasing.models.lease import ApplicationMetadata
from leasing.models.tenant import Tenant
from leasing.models.types import LeaseWithTenants
from leasing.serializers.debt_collection import (
    CollectionCourtDecisionSerializer,
    CollectionLetterSerializer,
    CollectionNoteSerializer,
)
from leasing.serializers.invoice import (
    InvoiceNoteCreateUpdateSerializer,
    InvoiceNoteSerializer,
)
from leasing.serializers.types import RelatedLeases
from plotsearch.models import (
    AreaSearch,
    PlotSearch,
    RelatedPlotApplication,
    TargetStatus,
)
from plotsearch.utils import get_applicant
from users.models import User
from users.serializers import UserSerializer

from ..models import (
    Contact,
    District,
    Financing,
    Hitas,
    IntendedUse,
    Lease,
    LeaseIdentifier,
    LeaseType,
    Municipality,
    NoticePeriod,
    Regulation,
    SpecialProject,
    StatisticalUse,
    SupportiveHousing,
)
from .contact import ContactSerializer
from .contract import ContractCreateUpdateSerializer, ContractSerializer
from .decision import DecisionCreateUpdateNestedSerializer, DecisionSerializer
from .inspection import InspectionSerializer
from .land_area import (
    LeaseAreaCreateUpdateSerializer,
    LeaseAreaListSerializer,
    LeaseAreaSerializer,
    LeaseAreaSuccinctWithGeometryListSerializer,
)
from .rent import (
    LeaseBasisOfRentCreateUpdateSerializer,
    LeaseBasisOfRentSerializer,
    RentCreateUpdateSerializer,
    RentSerializer,
)
from .service_unit import ServiceUnitSerializer
from .tenant import TenantCreateUpdateSerializer, TenantSerializer
from .utils import (
    InstanceDictPrimaryKeyRelatedField,
    NameModelSerializer,
    UpdateNestedMixin,
)


class ContentTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentType
        fields = (
            "id",
            "model",
        )


class DistrictSerializer(serializers.ModelSerializer):
    class Meta:
        model = District
        fields = "__all__"


class FinancingSerializer(serializers.ModelSerializer):
    class Meta:
        model = Financing
        fields = "__all__"


class HitasSerializer(serializers.ModelSerializer):
    class Meta:
        model = Hitas
        fields = "__all__"


class IntendedUseSerializer(serializers.ModelSerializer):
    class Meta:
        ref_name = "lease_intended_use"
        model = IntendedUse
        fields = "__all__"


class LeaseTypeSerializer(EnumSupportSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = LeaseType
        fields = "__all__"


class MunicipalitySerializer(NameModelSerializer):
    class Meta:
        model = Municipality
        fields = "__all__"


class NoticePeriodSerializer(EnumSupportSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = NoticePeriod
        fields = "__all__"


class RegulationSerializer(NameModelSerializer):
    class Meta:
        model = Regulation
        fields = "__all__"


class StatisticalUseSerializer(NameModelSerializer):
    class Meta:
        model = StatisticalUse
        fields = "__all__"


class SupportiveHousingSerializer(NameModelSerializer):
    class Meta:
        model = SupportiveHousing
        fields = "__all__"


class SpecialProjectSerializer(NameModelSerializer):
    class Meta:
        model = SpecialProject
        fields = "__all__"


class ReservationProcedureSerializer(NameModelSerializer):
    class Meta:
        model = ReservationProcedure
        fields = "__all__"


class LeaseIdentifierSerializer(serializers.ModelSerializer):
    type = LeaseTypeSerializer()
    municipality = MunicipalitySerializer()
    district = DistrictSerializer()

    class Meta:
        model = LeaseIdentifier
        fields = ("type", "municipality", "district", "sequence", "identifier")


class ApplicationMetadataSerializer(
    FieldPermissionsSerializerMixin, serializers.ModelSerializer
):

    class Meta:
        model = ApplicationMetadata
        fields = "__all__"


class TargetStatusSuccinctSerializer(serializers.ModelSerializer):
    received_at = serializers.DateTimeField(source="answer.created_at")

    class Meta:
        model = TargetStatus
        fields = (
            "id",
            "application_identifier",
            "received_at",
        )


class PlotSearchSuccinctSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    begin_at = serializers.DateTimeField()
    end_at = serializers.DateTimeField()
    type = serializers.CharField(source="subtype.plot_search_type.name")
    subtype = serializers.CharField(source="subtype.name")

    class Meta:
        model = PlotSearch
        fields = (
            "id",
            "name",
            "begin_at",
            "end_at",
            "type",
            "subtype",
        )


class AreaSearchSuccinctSerializer(serializers.ModelSerializer):
    intended_use = serializers.CharField(source="intended_use.name")
    applicant_names = serializers.SerializerMethodField()

    @staticmethod
    def get_applicant_names(obj):
        answer = getattr(obj, "answer", None)
        applicant_list = list()
        if answer is None:
            return applicant_list
        get_applicant(answer, applicant_list)
        return applicant_list

    class Meta:
        model = AreaSearch
        fields = (
            "id",
            "identifier",
            "received_date",
            "start_date",
            "end_date",
            "intended_use",
            "applicant_names",
        )


class LeaseSuccinctSerializer(
    EnumSupportSerializerMixin,
    FieldPermissionsSerializerMixin,
    serializers.ModelSerializer,
):
    id = serializers.ReadOnlyField()
    type = LeaseTypeSerializer()
    municipality = MunicipalitySerializer()
    district = DistrictSerializer()
    identifier = LeaseIdentifierSerializer(read_only=True)
    service_unit = ServiceUnitSerializer()
    application_metadata = ApplicationMetadataSerializer(
        many=False, required=False, allow_null=True
    )

    class Meta:
        model = Lease
        fields = (
            "id",
            "deleted",
            "created_at",
            "modified_at",
            "type",
            "municipality",
            "district",
            "identifier",
            "start_date",
            "end_date",
            "state",
            "rent_info_completed_at",
            "invoicing_enabled_at",
            "reference_number",
            "note",
            "preparer",
            "is_subject_to_vat",
            "service_unit",
            "application_metadata",
        )


class RelatedPlotApplicationSerializer(serializers.ModelSerializer):
    content_type = ContentTypeSerializer(read_only=True)
    content_type_id = serializers.IntegerField(write_only=True)
    content_object = serializers.SerializerMethodField()

    def get_content_object(self, obj):
        content_type = obj.content_type
        if content_type.model == "areasearch":
            serializer = AreaSearchSuccinctSerializer(obj.content_object)
        elif content_type.model == "targetstatus":
            serializer = TargetStatusSuccinctSerializer(obj.content_object)
        elif content_type.model == "plotsearch":
            serializer = PlotSearchSuccinctSerializer(obj.content_object)
        else:
            return None
        return serializer.data

    class Meta:
        model = RelatedPlotApplication
        fields = (
            "id",
            "lease",
            "content_type",
            "content_object",
            "content_type_id",
        )
        read_only_fields = ("content_object",)


class LeaseSuccinctWithPlotSearchInformationSerializer(LeaseSuccinctSerializer):
    tenant_names = serializers.SerializerMethodField(read_only=True)
    plot_searches = serializers.SerializerMethodField(read_only=True, required=False)
    related_plot_applications = RelatedPlotApplicationSerializer(
        read_only=True, many=True
    )
    target_statuses = TargetStatusSuccinctSerializer(
        read_only=True, many=True, required=False
    )
    area_searches = AreaSearchSuccinctSerializer(
        read_only=True, many=True, required=False
    )

    def get_tenant_names(self, obj: Lease) -> list[str]:
        today = timezone.now().date()
        tenant_names: list[str] = []
        tenants: QuerySet[Tenant] = obj.tenants.all()

        for tenant in tenants:
            tenant_contacts: QuerySet[TenantContact] = tenant.tenantcontact_set.all()

            for tenant_contact in tenant_contacts:
                is_active_tenant = tenant_contact.type == TenantContactType.TENANT and (
                    tenant_contact.end_date is None or tenant_contact.end_date >= today
                )
                if is_active_tenant:
                    tenant_names.append(tenant_contact.contact.get_name())

        return tenant_names

    def get_plot_searches(self, obj: Lease):
        """Return the PlotSearches associated with the Lease via
        PlotSearchTarget->PlanUnit->LeaseArea->Lease, and/or
        PlotSearchTarget->CustomDetailedPlan->LeaseArea->Lease, if any."""
        plot_searches = PlotSearch.objects.filter(
            Q(plot_search_targets__plan_unit__lease_area__lease=obj)
            | Q(plot_search_targets__custom_detailed_plan__lease_area__lease=obj)
        )

        serializer = PlotSearchSuccinctSerializer(plot_searches, many=True)
        return serializer.data

    class Meta:
        model = Lease
        fields = (
            "id",
            "deleted",
            "created_at",
            "modified_at",
            "type",
            "municipality",
            "district",
            "identifier",
            "start_date",
            "end_date",
            "state",
            "rent_info_completed_at",
            "invoicing_enabled_at",
            "reference_number",
            "note",
            "preparer",
            "is_subject_to_vat",
            "service_unit",
            "target_statuses",
            "tenant_names",
            "plot_searches",
            "area_searches",
            "related_plot_applications",
        )


class LeaseSuccinctWithGeometrySerializer(LeaseSuccinctSerializer):
    lease_areas = LeaseAreaSuccinctWithGeometryListSerializer(
        many=True, required=False, allow_null=True
    )

    class Meta:
        model = Lease
        fields = (
            "id",
            "identifier",
            "start_date",
            "end_date",
            "state",
            "lease_areas",
        )


class RelatedLeaseSerializer(EnumSupportSerializerMixin, serializers.ModelSerializer):
    def validate(self, data):
        if data["from_lease"] == data["to_lease"]:
            raise serializers.ValidationError(
                _("from_lease and to_lease cannot be the same Lease")
            )

        return data

    class Meta:
        model = RelatedLease
        fields = "__all__"


class LeaseSerializerBase(
    EnumSupportSerializerMixin,
    FieldPermissionsSerializerMixin,
    serializers.ModelSerializer,
):
    id = serializers.ReadOnlyField()
    type = LeaseTypeSerializer()
    municipality = MunicipalitySerializer()
    district = DistrictSerializer()
    identifier = LeaseIdentifierSerializer(read_only=True)
    tenants = TenantSerializer(many=True, required=False, allow_null=True)
    lease_areas = LeaseAreaSerializer(many=True, required=False, allow_null=True)
    lessor = ContactSerializer(required=False, allow_null=True)
    intended_use = IntendedUseSerializer(required=False, allow_null=True)
    contracts = ContractSerializer(many=True, required=False, allow_null=True)
    decisions = DecisionSerializer(many=True, required=False, allow_null=True)
    inspections = InspectionSerializer(many=True, required=False, allow_null=True)
    rents = RentSerializer(many=True, required=False, allow_null=True)
    basis_of_rents = LeaseBasisOfRentSerializer(
        many=True, required=False, allow_null=True
    )
    collection_court_decisions = CollectionCourtDecisionSerializer(
        many=True, required=False, allow_null=True
    )
    collection_letters = CollectionLetterSerializer(
        many=True, required=False, allow_null=True
    )
    collection_notes = CollectionNoteSerializer(
        many=True, required=False, allow_null=True
    )
    invoice_notes = InvoiceNoteSerializer(many=True, required=False, allow_null=True)
    application_metadata = ApplicationMetadataSerializer(
        many=False, required=False, allow_null=True
    )
    service_unit = ServiceUnitSerializer(read_only=True)

    class Meta:
        model = Lease
        exclude = ("related_leases",)


class LeaseListSerializer(LeaseSerializerBase):
    basis_of_rents = None
    contracts = None
    decisions = None
    inspections = None
    rents = None
    related_leases = None
    lease_areas = LeaseAreaListSerializer(many=True, required=False, allow_null=True)
    collection_court_decisions = None
    collection_letters = None
    collection_notes = None


def get_related_lease_edges(lease_id) -> tuple[set[RelatedLease], set[int]]:
    visited_lease_ids = {lease_id}
    edges = set()
    queue = [lease_id]

    while queue:
        current_id = queue.pop()

        related = RelatedLease.objects.filter(
            Q(from_lease=current_id) | Q(to_lease=current_id)
        ).select_related("to_lease", "from_lease")

        for edge in related:
            # Skip theoretically possible self referential edges to avoid unnecessary loops
            if edge.from_lease_id == edge.to_lease_id:
                continue

            edges.add(edge)

            for neighbor_id in (edge.from_lease_id, edge.to_lease_id):
                if neighbor_id not in visited_lease_ids:
                    visited_lease_ids.add(neighbor_id)
                    queue.append(neighbor_id)

    return edges, visited_lease_ids


def get_related_leases(obj: Lease, context: dict) -> RelatedLeases:
    """Builds related lease graph as a flat lease dict with oriented edges
    so the full graph structure is easily understood.
    """
    edges, lease_ids = get_related_lease_edges(obj.id)

    leases = (
        Lease.objects.filter(id__in=lease_ids)
        .select_related(
            "type", "municipality", "district", "identifier", "service_unit"
        )
        .prefetch_related("tenants__tenantcontact_set__contact")
    )
    serialized_leases = LeaseSuccinctWithPlotSearchInformationSerializer(
        leases, many=True, context=context
    ).data

    return {
        "leases": {str(lease["id"]): lease for lease in serialized_leases},
        "edges": [
            {
                "predecessor": edge.from_lease_id,
                "successor": edge.to_lease_id,
                "related_lease_id": edge.id,
            }
            for edge in edges
        ],
    }


class LeaseRetrieveSerializer(LeaseSerializerBase):
    related_leases = serializers.SerializerMethodField()
    related_plot_applications = RelatedPlotApplicationSerializer(
        read_only=True, many=True
    )
    target_statuses = TargetStatusSuccinctSerializer(
        read_only=True, many=True, required=False
    )
    plot_searches = serializers.SerializerMethodField(read_only=True, required=False)
    area_searches = AreaSearchSuccinctSerializer(
        read_only=True, many=True, required=False
    )
    preparer = UserSerializer()
    infill_development_compensations = serializers.SerializerMethodField()
    email_logs = serializers.SerializerMethodField()
    area_notes = serializers.SerializerMethodField()
    matching_basis_of_rents = serializers.SerializerMethodField()

    def get_related_leases(self, obj: Lease):
        return get_related_leases(obj, self.context)

    def get_plot_searches(self, obj: Lease):
        return LeaseSuccinctWithPlotSearchInformationSerializer.get_plot_searches(
            self, obj
        )

    def override_permission_check_field_name(self, field_name):
        if field_name == "infill_development_compensations":
            return "infill_development_compensation_leases"

        if field_name in ("area_notes", "email_logs"):
            return "lease_areas"

        return field_name

    def get_infill_development_compensations(self, obj):
        infill_development_compensations = InfillDevelopmentCompensation.objects.filter(
            infill_development_compensation_leases__lease__id=obj.id
        )

        return [
            {"id": idc.id, "name": idc.name} for idc in infill_development_compensations
        ]

    def get_email_logs(self, obj):
        from leasing.serializers.email import EmailLogSerializer

        lease_content_type = ContentType.objects.get_for_model(obj)
        email_logs = EmailLog.objects.filter(
            content_type=lease_content_type, object_id=obj.id
        ).order_by(Coalesce("scheduled_date", "created_at").asc(), "-id")

        return EmailLogSerializer(email_logs, many=True).data

    def get_area_notes(self, obj):
        from leasing.serializers.area_note import AreaNoteSerializer

        area_notes = None
        combined_area = obj.lease_areas.aggregate(union=Union("geometry"))["union"]
        if combined_area:
            area_notes = AreaNote.objects.filter(geometry__intersects=combined_area)

        return AreaNoteSerializer(area_notes, many=True).data

    def get_matching_basis_of_rents(self, obj):
        from leasing.serializers.basis_of_rent import BasisOfRentSerializer

        q = Q()
        property_identifiers = obj.lease_areas.values_list("identifier", flat=True)
        if property_identifiers:
            q = Q(property_identifiers__identifier__in=property_identifiers)

        combined_area = obj.lease_areas.aggregate(union=Union("geometry"))["union"]
        if combined_area:
            q |= Q(geometry__intersects=combined_area)

        if not q:
            return []

        return BasisOfRentSerializer(BasisOfRent.objects.filter(q), many=True).data

    class Meta:
        model = Lease
        fields = "__all__"
        exclude = None


class SameServiceUnitValidator:
    requires_context = True

    def __init__(self):
        pass

    def __call__(self, value, serializer_field):
        if (
            not hasattr(value, "get_service_unit")
            or not serializer_field.parent.instance
            or not hasattr(serializer_field.parent.instance, "get_service_unit")
        ):
            return

        if (
            value.get_service_unit()
            != serializer_field.parent.instance.get_service_unit()
        ):
            raise serializers.ValidationError(
                _("Must be from the same service unit as the parent")
            )


class LeaseUpdateSerializer(
    UpdateNestedMixin,
    EnumSupportSerializerMixin,
    FieldPermissionsSerializerMixin,
    serializers.ModelSerializer,
):
    id = serializers.ReadOnlyField()
    identifier = LeaseIdentifierSerializer(read_only=True)
    tenants = TenantCreateUpdateSerializer(many=True, required=False, allow_null=True)
    lease_areas = LeaseAreaCreateUpdateSerializer(
        many=True, required=False, allow_null=True
    )
    lessor = InstanceDictPrimaryKeyRelatedField(
        instance_class=Contact,
        queryset=Contact.objects.filter(is_lessor=True),
        related_serializer=ContactSerializer,
        required=False,
        allow_null=True,
        validators=[SameServiceUnitValidator()],
    )
    intended_use = InstanceDictPrimaryKeyRelatedField(
        instance_class=IntendedUse,
        queryset=IntendedUse.objects.all(),
        related_serializer=IntendedUseSerializer,
        required=False,
        allow_null=True,
        validators=[SameServiceUnitValidator()],
    )
    contracts = ContractCreateUpdateSerializer(
        many=True, required=False, allow_null=True
    )
    decisions = DecisionCreateUpdateNestedSerializer(
        many=True, required=False, allow_null=True
    )
    inspections = InspectionSerializer(many=True, required=False, allow_null=True)
    rents = RentCreateUpdateSerializer(many=True, required=False, allow_null=True)
    basis_of_rents = LeaseBasisOfRentCreateUpdateSerializer(
        many=True, required=False, allow_null=True
    )
    preparer = InstanceDictPrimaryKeyRelatedField(
        instance_class=User,
        queryset=User.objects.all(),
        related_serializer=UserSerializer,
        required=False,
        allow_null=True,
    )
    related_leases = serializers.SerializerMethodField()
    notice_period = serializers.PrimaryKeyRelatedField(
        required=False,
        allow_null=True,
        queryset=NoticePeriod.objects.all()
        .annotate(duration_as_interval=Cast("duration", DurationField()))
        .order_by("duration_as_interval"),
    )
    invoice_notes = InvoiceNoteCreateUpdateSerializer(
        many=True, required=False, allow_null=True
    )
    application_metadata = ApplicationMetadataSerializer(
        many=False, required=False, allow_null=True
    )
    service_unit = InstanceDictPrimaryKeyRelatedField(
        instance_class=ServiceUnit,
        queryset=ServiceUnit.objects.all(),
        related_serializer=ServiceUnitSerializer,
        required=True,
    )

    def get_related_leases(self, obj: Lease):
        return get_related_leases(obj, self.context)

    def validate_service_unit(self, value):
        request = self.context.get("request")
        if not request or request.user.is_superuser:
            return value

        # TODO: Should the users in the admin group have the permission to change the service unit?
        if value != self.instance.service_unit:
            raise serializers.ValidationError(_("Cannot change service unit"))

        return value

    def validate_application_metadata(self, value):
        if self.instance is None:
            return value

        application_received_at = (
            value.get("application_received_at") if value else None
        )

        if self.instance.service_unit.is_application_received_at_mandatory and (
            value is None or application_received_at is None
        ):
            raise serializers.ValidationError(
                _(
                    "'Application received at' is a mandatory field for this service unit"
                )
            )
        return value

    class Meta:
        model = Lease
        fields = "__all__"
        read_only_fields = ("invoicing_enabled_at", "rent_info_completed_at")


class LeaseCreateSerializer(LeaseUpdateSerializer):
    relate_to = serializers.PrimaryKeyRelatedField(
        required=False, allow_null=True, queryset=Lease.objects.all()
    )
    relation_type = EnumField(required=False, allow_null=True, enum=LeaseRelationType)

    def override_permission_check_field_name(self, field_name):
        if field_name in ("relate_to", "relation_type"):
            return "related_leases"

        return field_name

    def validate_service_unit(self, value):
        request = self.context.get("request")
        if not request or request.user.is_superuser:
            return value

        if value not in request.user.service_units.all():
            raise serializers.ValidationError(
                _("Can only add leases to service units the user is a member of")
            )

        return value

    def validate(self, attrs):
        application_received_at = (attrs.get("application_metadata", {}) or {}).get(
            "application_received_at"
        )
        service_unit = attrs.get("service_unit")
        if service_unit.is_application_received_at_mandatory and (
            application_received_at is None
        ):
            raise serializers.ValidationError(
                _(
                    "'Application received at' is a mandatory field for this service unit"
                )
            )
        return attrs

    class Meta:
        model = Lease
        fields = "__all__"
        read_only_fields = ("invoicing_enabled_at", "rent_info_completed_at")


class LeasesForContactSerializer(serializers.ModelSerializer):
    identifier = LeaseIdentifierSerializer(read_only=True)
    # is_active, has_overdue_invoices and contact_role_active are annotated in
    # LeasesForContactViewSet.get_queryset() so the same values drive both the
    # response and the ordering.
    is_active = serializers.BooleanField(read_only=True)
    has_overdue_invoices = serializers.BooleanField(read_only=True)
    contact_roles = serializers.SerializerMethodField()
    contact_role_active = serializers.BooleanField(read_only=True)

    def _get_contact_id(self):
        contact_id = self.context["request"].query_params.get("contact")
        try:
            return int(contact_id)
        except (TypeError, ValueError):
            return None

    def get_contact_roles(self, obj: LeaseWithTenants):
        contact_id = self._get_contact_id()
        if not contact_id:
            return []
        role_values = (
            obj.tenants.filter(
                deleted__isnull=True,
                tenantcontact__contact_id=contact_id,
                tenantcontact__deleted__isnull=True,
            )
            .values_list("tenantcontact__type", flat=True)
            .distinct()
        )
        return sorted({getattr(v, "value", v) for v in role_values})

    class Meta:
        model = Lease
        fields = (
            "id",
            "identifier",
            "start_date",
            "end_date",
            "is_active",
            "has_overdue_invoices",
            "contact_roles",
            "contact_role_active",
        )
