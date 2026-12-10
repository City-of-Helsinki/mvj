import io

from auditlog.registry import auditlog
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from docxtpl import DocxTemplate
from enumfields import EnumField

from field_permissions.registry import field_permissions
from file_operations.private_files import PrivateFileField
from file_operations.viewsets.mixins import FileScanMixin
from leasing.enums import CollectionStage
from users.models import User
from utils.mixins import TimeStampedSafeDeleteModel


def get_collection_letter_file_upload_to(instance, filename):
    return "/".join(["collection_letters", str(instance.lease.id), filename])


class CollectionLetter(FileScanMixin, TimeStampedSafeDeleteModel):
    """
    In Finnish: Perintäkirje
    """

    lease = models.ForeignKey(
        "leasing.Lease",
        verbose_name=_("Lease"),
        related_name="collection_letters",
        on_delete=models.PROTECT,
    )

    # In Finnish: Tiedosto
    file = PrivateFileField(
        upload_to=get_collection_letter_file_upload_to,
        verbose_name=_("File"),
        blank=False,
        null=False,
    )

    # In Finnish: Lataaja
    uploader = models.ForeignKey(
        User, verbose_name=_("Uploader"), related_name="+", on_delete=models.PROTECT
    )

    # In Finnish: Latausaika
    uploaded_at = models.DateTimeField(
        auto_now_add=True, verbose_name=_("Time uploaded")
    )

    recursive_get_related_skip_relations = ["lease"]

    class Meta:
        verbose_name = pgettext_lazy("Model name", "Collection letter")
        verbose_name_plural = pgettext_lazy("Model name", "Collection letters")
        ordering = ["-uploaded_at"]


class CollectionLetterTemplate(TimeStampedSafeDeleteModel):
    """
    In Finnish: Perintäkirjepohja
    """

    name = models.CharField(verbose_name=_("Name"), max_length=255)
    file = PrivateFileField(
        upload_to="collection_letter_templates/",
        verbose_name=_("File"),
        blank=False,
        null=False,
    )

    class Meta:
        verbose_name = pgettext_lazy("Model name", "Collection letter template")
        verbose_name_plural = pgettext_lazy("Model name", "Collection letter templates")
        ordering = ["name"]

    def __str__(self):
        return self.name

    def render_document(self, data):
        doc = DocxTemplate(self.file.path)
        doc.render(data)
        output = io.BytesIO()
        doc.save(output)

        return output.getvalue()


class CollectionNote(TimeStampedSafeDeleteModel):
    """
    In Finnish: Huomautus (perintä)
    """

    lease = models.ForeignKey(
        "leasing.Lease",
        verbose_name=_("Lease"),
        related_name="collection_notes",
        on_delete=models.PROTECT,
    )

    note = models.TextField(verbose_name=_("Note"), null=True, blank=True)

    user = models.ForeignKey(
        User, verbose_name=_("User"), related_name="+", on_delete=models.PROTECT
    )

    collection_stage = EnumField(
        CollectionStage,
        verbose_name=_("Collection stage"),
        null=True,
        blank=True,
        max_length=50,
    )

    invoices = models.ManyToManyField(
        "leasing.Invoice",
        verbose_name=_("Invoices"),
        related_name="+",
        blank=True,
    )

    sent_date = models.DateField(verbose_name=_("Sent date"), null=True, blank=True)

    inspection_date = models.DateField(
        verbose_name=_("Inspection date"), null=True, blank=True
    )

    postpone_date = models.DateField(
        verbose_name=_("Postpone date"), null=True, blank=True
    )

    entire_lease = models.BooleanField(
        verbose_name=_("Entire lease"),
        default=False,
    )

    generated_decision = models.OneToOneField(
        "leasing.Decision",
        verbose_name=_("Generated decision"),
        related_name="source_collection_note",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
    )

    recursive_get_related_skip_relations = ["lease"]

    class Meta:
        verbose_name = pgettext_lazy("Model name", "Collection letter note")
        verbose_name_plural = pgettext_lazy("Model name", "Collection letter notes")
        ordering = ["-created_at"]


def get_collection_court_decision_file_upload_to(instance, filename):
    return "/".join(["court_decisions", str(instance.lease.id), filename])


class CollectionCourtDecision(FileScanMixin, TimeStampedSafeDeleteModel):
    """
    In Finnish: Oikeuden päätös
    """

    lease = models.ForeignKey(
        "leasing.Lease",
        verbose_name=_("Lease"),
        related_name="collection_court_decisions",
        on_delete=models.PROTECT,
    )

    # In Finnish: Tiedosto
    file = PrivateFileField(
        upload_to=get_collection_court_decision_file_upload_to,
        verbose_name=_("File"),
        blank=False,
        null=False,
    )

    # In Finnish: Päätöspäivämäärä
    decision_date = models.DateField(
        verbose_name=_("Decision date"), null=True, blank=True
    )

    # In Finnish: Huomautus
    note = models.TextField(verbose_name=_("Note"), null=True, blank=True)

    # In Finnish: Lataaja
    uploader = models.ForeignKey(
        User, verbose_name=_("Uploader"), related_name="+", on_delete=models.PROTECT
    )

    # In Finnish: Latausaika
    uploaded_at = models.DateTimeField(
        auto_now_add=True, verbose_name=_("Time uploaded")
    )

    recursive_get_related_skip_relations = ["lease", "uploader"]

    class Meta:
        verbose_name = pgettext_lazy("Model name", "Collection court decision")
        verbose_name_plural = pgettext_lazy("Model name", "Collection court decisions")
        ordering = ["-uploaded_at"]


class InterestRate(models.Model):
    """
    In Finnish: Korko
    """

    start_date = models.DateField(verbose_name=_("Start date"))
    end_date = models.DateField(verbose_name=_("End date"))
    # In Finnish: Viitekorko
    reference_rate = models.DecimalField(
        verbose_name=_("Reference rate"), max_digits=10, decimal_places=2
    )
    # In Finnish: Viivästyskorko
    penalty_rate = models.DecimalField(
        verbose_name=_("Penalty rate"), max_digits=10, decimal_places=2
    )

    class Meta:
        verbose_name = pgettext_lazy("Model name", "Interest rate")
        verbose_name_plural = pgettext_lazy("Model name", "Interest rates")

    def __str__(self):
        return "{} - {}".format(self.start_date, self.end_date)


auditlog.register(CollectionLetter)
auditlog.register(CollectionLetterTemplate)
auditlog.register(CollectionNote)
auditlog.register(CollectionCourtDecision)
auditlog.register(InterestRate)

field_permissions.register(CollectionLetter, exclude_fields=["lease"])
field_permissions.register(CollectionNote, exclude_fields=["lease"])
field_permissions.register(CollectionCourtDecision, exclude_fields=["lease"])
