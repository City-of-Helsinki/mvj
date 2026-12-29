import datetime

import pytest
from django.contrib.gis.geos import GEOSGeometry
from django.utils import timezone
from faker import Faker

from forms.models.form import EntrySection
from leasing.enums import PlotSearchTargetType

fake = Faker("fi_FI")


@pytest.fixture
def plot_search_test_data(
    plot_search_factory,
    plot_search_type_factory,
    plot_search_subtype_factory,
    plot_search_stage_factory,
    user_factory,
):
    plot_search_type = plot_search_type_factory(name="Test type")
    plot_search_subtype = plot_search_subtype_factory(
        name="Test subtype", plot_search_type=plot_search_type
    )
    plot_search_stage = plot_search_stage_factory(name="Test stage")
    preparer = user_factory(username="test_preparer")

    begin_at = (timezone.now() + datetime.timedelta(days=7)).replace(microsecond=0)
    end_at = (begin_at + datetime.timedelta(days=7)).replace(microsecond=0)

    plot_search = plot_search_factory(
        name="PS1",
        subtype=plot_search_subtype,
        stage=plot_search_stage,
        begin_at=begin_at,
        end_at=end_at,
    )
    plot_search.preparers.add(preparer)
    plot_search.save()

    return plot_search


@pytest.fixture
def area_search_test_data(
    area_search_factory,
    area_search_intended_use_factory,
    answer_factory,
    form_factory,
    user_factory,
):
    intended_use = area_search_intended_use_factory()
    form = form_factory(title=fake.word())
    user = user_factory(username=fake.name())
    area_search = area_search_factory(
        description_area=fake.paragraph(),
        description_intended_use=fake.paragraph(),
        intended_use=intended_use,
        geometry=GEOSGeometry(
            "MULTIPOLYGON (((24.967535 60.174334, 24.966888 60.173293, 24.970275 60.172791, 24.970922 60.17412, 24.967535 60.174334)))"  # noqa: E501
        ),
        answer=answer_factory(form=form, user=user),
    )

    return area_search


@pytest.fixture
def plot_search_target(
    plan_unit_factory,
    plot_search_target_factory_with_sub_factories,
    lease_test_data,
    plot_search_test_data,
):
    plan_unit = plan_unit_factory(
        identifier="PU1",
        area=1000,
        lease_area=lease_test_data["lease_area"],
        is_master=True,
    )

    plot_search_target = plot_search_target_factory_with_sub_factories(
        plot_search=plot_search_test_data,
        plan_unit=plan_unit,
        target_type=PlotSearchTargetType.SEARCHABLE,
    )

    return plot_search_target


@pytest.fixture
def basic_answer(
    answer_factory,
    entry_section_factory,
    entry_factory,
    basic_template_form,
    user_factory,
):
    form = basic_template_form
    user = user_factory(username=fake.name())
    answer = answer_factory(form=form, user=user)
    entry_section = None

    for section in answer.form.sections.all():
        if not EntrySection.objects.filter(
            identifier=section.get_root(section).identifier
        ).exists():
            entry_section = entry_section_factory(
                answer=answer, identifier=section.get_root(section).identifier
            )
        for field in section.fields.all():
            entry_factory(entry_section=entry_section, field=field, value=fake.name())

    return answer


@pytest.fixture
def basic_template_form(
    form_factory,
    section_factory,
    field_factory,
    choice_factory,
):
    form = form_factory(
        name=fake.name(),
        description=fake.sentence(),
        is_template=True,
        title=fake.name(),
    )

    # Root applicant section
    applicant_section = section_factory(
        form=form,
        title="Hakijan tiedot",
        add_new_allowed=True,
        add_new_text="Add new applicant",
        identifier="hakijan-tiedot",
    )

    # Company applicant
    company_applicant_section = section_factory(
        form=form,
        parent=applicant_section,
        title="Company information",
        visible=False,
        identifier="company-information",
    )
    field_factory(
        label="Company name",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="company-name",
    )
    field_factory(
        label="Business ID",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="business-id",
    )
    field_factory(
        label="Language",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="language",
    )
    field_factory(
        label="Y-tunnus",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="y-tunnus",
    )
    field_factory(
        label="Hallintaosuus",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="hallintaosuus",
    )

    # Subsection for company's contact person information
    contact_person_company_applicant_section = section_factory(
        form=form,
        parent=company_applicant_section,
        title="Contact person",
        identifier="contact-person",
    )
    field_factory(
        label="First name",
        section=contact_person_company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="first-name",
    )
    field_factory(
        label="Last name",
        section=contact_person_company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="last-name",
    )
    field_factory(
        label="Personal identity code",
        section=contact_person_company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="personal-identity-code",
    )
    field_factory(
        label="Henkilötunnus",
        section=contact_person_company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="henkilotunnus",
    )

    # Person applicant
    person_applicant_section = section_factory(
        form=form,
        parent=applicant_section,
        title="Person information",
        visible=False,
        identifier="person-information",
    )
    field_factory(
        label="First name",
        section=person_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="first-name-1",
    )
    field_factory(
        label="Last name",
        section=person_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="last-name-1",
    )
    field_factory(
        label="Personal identity code",
        section=person_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="personal-identity-code-1",
    )

    # Subsection for person's contact person information
    person_contact_person_section = section_factory(
        form=form,
        parent=person_applicant_section,
        title="Contact person",
        identifier="contact-person",
    )
    field_factory(
        label="Different than applicant",
        section=person_contact_person_section,
        type="checkbox",
        action="ToggleEnableInSection=" + person_contact_person_section.identifier,
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        identifier="different-than-applicant",
    )
    field_factory(
        label="First name",
        section=person_contact_person_section,
        type="textbox",
        enabled=False,
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="first-name-2",
    )
    field_factory(
        label="Last name",
        section=person_contact_person_section,
        type="textbox",
        enabled=False,
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="last-name-2",
    )
    field_factory(
        label="Personal identity code",
        section=person_contact_person_section,
        type="textbox",
        enabled=False,
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="personal-identity-code-2",
    )

    additional_info_applicant_section = section_factory(
        form=form,
        parent=applicant_section,
        title="Additional information",
        identifier="additional-information",
    )
    field_factory(
        label="Additional information",
        section=additional_info_applicant_section,
        type="textarea",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="additional-information",
    )

    # Applicant switcher: Company / Person
    applicant_type_switcher_field = field_factory(
        section=applicant_section,
        type="radiobuttoninline",
        label=fake.name(),
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="applicant-switch",
    )
    choice_factory(
        field=applicant_type_switcher_field,
        text="Company",
        value="1",
        action="ShowSection="
        + company_applicant_section.identifier
        + ", HideSection="
        + person_applicant_section.identifier,
    )
    choice_factory(
        field=applicant_type_switcher_field,
        text="Person",
        value="2",
        action="ShowSection="
        + person_applicant_section.identifier
        + ", HideSection="
        + company_applicant_section.identifier,
    )

    # Root application target section
    application_target_section = section_factory(
        form=form, title="Application target", identifier="application-target"
    )

    target_previously_received_when_field = field_factory(
        label="Have you previously received a plot of land from the city?",
        section=application_target_section,
        type="radiobuttoninline",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="have-you-ever",
    )
    choice_factory(
        field=target_previously_received_when_field,
        text="No",
        value="1",
        action=fake.sentence(),
    )
    choice_factory(
        field=target_previously_received_when_field,
        text="Yes",
        value="2",
        has_text_input=True,
        action=fake.sentence(),
    )

    plot_what_application_applies_field = field_factory(
        label="The plot what the application applies",
        section=application_target_section,
        type="dropdown",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="the-plot-what",
    )
    choice_factory(
        field=plot_what_application_applies_field,
        text="Plot A",
        value="1",
        action=fake.sentence(),
    )
    choice_factory(
        field=plot_what_application_applies_field,
        text="Plot B",
        value="2",
        action=fake.sentence(),
    )

    field_factory(
        label="%-grounds",
        section=application_target_section,
        type="textbox",
        hint_text="€/k-m2",
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="percentage-grounds",
    )
    field_factory(
        label="Form of financing and management",
        section=application_target_section,
        type="checkbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="form-of-financing",
    )
    choice_factory(
        field=plot_what_application_applies_field,
        text="Form A",
        value="1",
        action=fake.sentence(),
    )
    choice_factory(
        field=plot_what_application_applies_field,
        text="Form B",
        value="2",
        action=fake.sentence(),
    )
    choice_factory(
        field=plot_what_application_applies_field,
        text="Other:",
        value="3",
        has_text_input=True,
        action=fake.sentence(),
    )

    field_factory(
        label="Reference attachments",
        section=application_target_section,
        type="uploadfiles",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="reference-attachments",
    )

    return form


@pytest.fixture
def area_search_template_form(
    form_factory, section_factory, field_factory, choice_factory
):
    form = form_factory(
        name=fake.name(),
        description=fake.sentence(),
        is_template=True,
        title=fake.name(),
    )
    # ATTENTION:
    # When creating (some) these objects, it is good
    # to know that supplying the `identifier` might not
    # actually set it, due to some logic in models save().
    # Seems like the `title` is used to generate an identifier.

    # Root applicant section
    applicant_section = section_factory(
        form=form,
        title="Hakijan tiedot",
        add_new_allowed=True,
        add_new_text="Add new applicant",
        identifier="hakijan-tiedot",  # applicant-information
    )
    # Applicant switcher: Company / Person
    applicant_type_switcher_field = field_factory(
        section=applicant_section,
        type="radiobuttoninline",
        label="Hakijan tyyppi",  # Applicant type
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="hakija",  # applicant
    )
    choice_factory(
        field=applicant_type_switcher_field,
        text="Yritys",  # Company
        value="1",
        action=f"ShowSection={applicant_section.identifier}",
    )
    choice_factory(
        field=applicant_type_switcher_field,
        text="Henkilö",  # Person
        value="2",
        action=f"ShowSection={applicant_section.identifier}",
    )

    # Company applicant
    company_applicant_section = section_factory(
        form=form,
        parent=applicant_section,
        title="Yrityksen tiedot",
        # visible=False,
        identifier="yrityksen-tiedot",  # company-information
    )
    field_factory(
        label="Yrityksen nimi",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="yrityksen-nimi",  # company-name
    )
    field_factory(
        label="Kieli",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="kieli",  # language
    )
    field_factory(
        label="Y-tunnus",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="y-tunnus",  # company-id
    )
    field_factory(
        label="Puhelinnumero",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="puhelinnumero",  # phone-number
    )
    field_factory(
        label="Sähköposti",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="sahkoposti",  # email
    )
    field_factory(
        label="Katuosoite",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="katuosoite",  # address
    )
    field_factory(
        label="Postinumero",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="postinumero",  # postal code
    )
    field_factory(
        label="Postitoimipaikka",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="postitoimipaikka",  # postal-district
    )
    field_factory(
        label="Maa",
        section=company_applicant_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="maa",  # country
    )
    field_factory(
        label="Hallintaosuus",
        section=company_applicant_section,
        type="fractional",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="hallintaosuus",  # control-share
    )

    # Subsection for company's billing information
    billing_information_section = section_factory(
        form=form,
        parent=company_applicant_section,
        title="Laskutustiedot",
        identifier="laskutustiedot",  # billing-information
    )
    field_factory(
        label="Kieli",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="kieli",  # language
    )
    field_factory(
        label="Puhelinnumero",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="puhelinnumero",  # phone-number
    )
    field_factory(
        label="Sähköposti",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="sahkoposti",  # email-address
    )
    field_factory(
        label="Katuosoite",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="katuosoite",  # road-address
    )
    field_factory(
        label="Postinumero",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="postinumero",  # postal-code
    )
    field_factory(
        label="Postitoimipaikka",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="postitoimipaikka",  # postal-district
    )
    field_factory(
        label="Maa",
        section=billing_information_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="maa",  # country
    )
    # Subsection for company's billing reference
    billing_reference_section = section_factory(
        form=form,
        parent=billing_information_section,
        title="Laskutusviite",
        identifier="laskutusviite",  # billing-reference
    )
    field_factory(
        label="Verkkolaskutusosoite",
        section=billing_reference_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="verkkolaskutusosoite",  # online-billin-address
    )
    field_factory(
        label="Laskutusviite",
        section=billing_reference_section,
        type="textbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="laskutusviite",  # billing-reference
    )

    # Root application target section
    application_decision_delivery_section = section_factory(
        form=form,
        title="Paatoksen toimitus",
        identifier="paatoksen-toimitus",  # decision-delivery
    )
    field_factory(
        label="Sahkoisesti ilmoittamaani sahkopostiosoitteeseen",
        section=application_decision_delivery_section,
        type="checkbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="sahkoisesti-ilmoittamaani-sahkopostiosoitteeseen",  # by-email
    )
    field_factory(
        label="Postitse ilmoittamaani postiosoitteeseen",
        section=application_decision_delivery_section,
        type="checkbox",
        hint_text=fake.sentence(),
        validation=fake.sentence(),
        action=fake.sentence(),
        identifier="postitse-ilmoittamaani-postiosoitteeseen",  # by-mail
    )

    return form


@pytest.fixture
def area_search_form(area_search_template_form):
    form = area_search_template_form
    form.is_template = False
    form.save()
    return form


@pytest.fixture
def related_plot_application_test_data(
    lease_factory,
    area_search_factory,
    area_search_intended_use_factory,
    target_status_factory,
    related_plot_application_factory,
):
    lease = lease_factory(
        type_id=1, municipality_id=1, district_id=5, notice_period_id=1
    )
    intended_use = area_search_intended_use_factory()
    area_search = area_search_factory(
        description_area=fake.name(),
        description_intended_use=fake.name(),
        intended_use=intended_use,
    )
    target_status = target_status_factory()
    related_plot_applications = []
    related_plot_applications.append(
        related_plot_application_factory(
            lease=lease,
            content_object=area_search,
        )
    )
    related_plot_applications.append(
        related_plot_application_factory(
            lease=lease,
            content_object=target_status,
        )
    )

    return {
        "lease": lease,
        "area_search": area_search,
        "target_status": target_status,
        "related_plot_applications": related_plot_applications,
    }
