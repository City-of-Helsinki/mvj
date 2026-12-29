import uuid

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from helusers.authz import UserAuthorization
from rest_framework.test import APIClient


@pytest.fixture
def gdpr_client(settings, user_factory):
    settings.GDPR_API_QUERY_SCOPE = "gdprquery"
    settings.GDPR_API_DELETE_SCOPE = "gdprdelete"
    settings.OIDC_API_TOKEN_AUTH = {
        "API_AUTHORIZATION_FIELD": "authorization.permissions.scopes"
    }
    user = user_factory(first_name="Test", last_name="Profile")
    client = APIClient()
    client.force_authenticate(
        user=user,
        token=UserAuthorization(
            user=user,
            api_token_payload={
                "amr": ["suomi_fi"],
                "authorization": {
                    "permissions": {"scopes": ["gdprquery", "gdprdelete"]}
                },
            },
        ),
    )
    return client, user


def profile_url(profile_uuid):
    return reverse("v1:gdpr:gdpr_v1", kwargs={"uuid": profile_uuid})


@pytest.mark.django_db
def test_gdpr_profile_remains_available_without_application_data(gdpr_client):
    client, user = gdpr_client
    url = profile_url(user.uuid)
    assert url == f"/v1/pub/gdpr-api/v1/profiles/{user.uuid}"
    response = client.get(url)
    assert response.status_code == 200
    values = {child["key"]: child.get("value") for child in response.data["children"]}
    assert values["FIRST_NAME"] == "Test"
    assert values["LAST_NAME"] == "Profile"
    assert {"ATTACHMENT", "AREASEARCH", "ANSWER"}.isdisjoint(values)


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "delete"])
def test_gdpr_unknown_profile_returns_no_content(gdpr_client, method):
    client, _user = gdpr_client
    response = getattr(client, method)(profile_url(uuid.uuid4()))
    assert response.status_code == 204


@pytest.mark.django_db
@pytest.mark.parametrize("dry_run", [True, False])
def test_gdpr_delete_and_dry_run_remain_functional(gdpr_client, dry_run):
    client, user = gdpr_client
    user_id = user.pk
    response = client.delete(
        profile_url(user.uuid), {"dry_run": dry_run}, format="json"
    )
    assert response.status_code == 204
    assert user.__class__.objects.filter(pk=user_id).exists() is dry_run
    assert (
        LogEntry.objects.filter(
            object_id=user_id, changes="GDPR API: User data deleted."
        ).exists()
        is not dry_run
    )
    if not dry_run:
        entry = LogEntry.objects.get(
            object_id=user_id, changes="GDPR API: User data deleted."
        )
        assert entry.actor_id is None
        assert not entry.actor_email


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "delete"])
def test_gdpr_rejects_access_to_another_profile(gdpr_client, user_factory, method):
    client, _user = gdpr_client
    other_user = user_factory()
    assert getattr(client, method)(profile_url(other_user.uuid)).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "delete"])
def test_gdpr_requires_authentication(gdpr_client, method):
    _client, user = gdpr_client
    assert getattr(APIClient(), method)(profile_url(user.uuid)).status_code == 401


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "delete"])
@pytest.mark.parametrize(
    "amr,scopes", [([], ["gdprquery", "gdprdelete"]), (["suomi_fi"], [])]
)
def test_gdpr_preserves_authentication_and_scope_checks(
    gdpr_client, method, amr, scopes
):
    client, user = gdpr_client
    client.force_authenticate(
        user=user,
        token=UserAuthorization(
            user=user,
            api_token_payload={
                "amr": amr,
                "authorization": {"permissions": {"scopes": scopes}},
            },
        ),
    )
    assert getattr(client, method)(profile_url(user.uuid)).status_code == 403
