import json
from unittest.mock import patch

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models
from django.http import FileResponse
from django.test import override_settings
from django.test.client import Client
from django.urls import reverse
from rest_framework import status as http_status

from file_operations.enums import FileScanResult
from file_operations.models.filescan import FileScanStatus, _scan_file_task
from leasing.enums import LeaseAreaAttachmentType
from leasing.models.debt_collection import CollectionCourtDecision, CollectionLetter
from leasing.models.infill_development_compensation import (
    InfillDevelopmentCompensationAttachment,
)
from leasing.models.inspection import InspectionAttachment
from leasing.models.land_area import LeaseAreaAttachment
from leasing.tests.factories import (
    InfillDevelopmentCompensationLeaseFactory,
    InspectionFactory,
    LeaseAreaFactory,
    LeaseFactory,
)

# Attachment classes, with their API routes
attachment_class_details = [
    (CollectionCourtDecision, "v1:collectioncourtdecision"),
    (CollectionLetter, "v1:collectionletter"),
    (
        InfillDevelopmentCompensationAttachment,
        "v1:infilldevelopmentcompensationattachment",
    ),
    (InspectionAttachment, "v1:inspectionattachment"),
    (LeaseAreaAttachment, "v1:leaseareaattachment"),
]


@override_settings(FLAG_FILE_SCAN=False)
@pytest.mark.parametrize("file_class, api_route_root", attachment_class_details)
def test_attachment_classes(
    django_db_setup,
    admin_client: Client,
    file_class: type[models.Model],
    api_route_root: str,
):
    """
    Test the entire file scanning process, starting from API request to
    create a new instance of an attachment class that utilizes file scanning,
    and verifying that downloads are allowed or denied when appropriate.
    """
    uploaded_file = SimpleUploadedFile(
        name="test_attachment.pdf", content=b"test", content_type="application/pdf"
    )

    with pytest.raises(FileScanStatus.DoesNotExist):
        # No FileScanStatuses should exist yet for this attachment model
        FileScanStatus.objects.get(
            content_type=ContentType.objects.get_for_model(file_class)
        )

    with override_settings(FLAG_FILE_SCAN=True):
        # Create one instance of the attachment class.
        # This is expected to create a corresponding FileScanStatus instance.
        with patch("file_operations.models.filescan.async_task") as _:
            path = reverse(f"{api_route_root}-list")
            request_details = _get_request_details(
                file_class,
                uploaded_file,
            )
            response = admin_client.post(
                path,
                request_details,
            )
            assert response.status_code == http_status.HTTP_201_CREATED

        attachment_id = response.data["id"]
        try:
            filescans = FileScanStatus.objects.filter(
                content_type=ContentType.objects.get_for_model(file_class),
                object_id=attachment_id,
            )
            assert filescans.count() == 1
        except FileScanStatus.DoesNotExist:
            pytest.fail()

        filescan = filescans.first()
        assert filescan is not None
        assert filescan.scan_result() == FileScanResult.PENDING

        # If file has not yet been scanned, deny download
        url_download = reverse(
            f"{api_route_root}-download", kwargs={"pk": attachment_id}
        )
        response = admin_client.get(path=url_download)
        assert response.status_code == http_status.HTTP_403_FORBIDDEN
        assert "error" in response.data.keys()

        # If a file has been scanned successfully with no detections, allow download
        _mock_scan_file_task_safe(filescan.pk)
        file_response: FileResponse = admin_client.get(path=url_download)
        uploaded_file.seek(0)
        assert file_response.status_code == http_status.HTTP_200_OK
        assert b"".join(file_response.streaming_content) == uploaded_file.read()

        # If scanning process encountered an error, deny download
        _mock_scan_file_task_error(filescan.pk)
        response = admin_client.get(path=url_download)
        assert response.status_code == http_status.HTTP_403_FORBIDDEN
        assert "error" in response.data.keys()

        # If file was deleted due to detected virus, deny download
        _mock_scan_file_task_unsafe(filescan.pk)
        response = admin_client.get(path=url_download)
        assert response.status_code == http_status.HTTP_410_GONE
        assert "error" in response.data.keys()


def _get_request_details(
    file_class: type[models.Model],
    file: SimpleUploadedFile,
) -> dict:
    match file_class.__name__:
        case CollectionLetter.__name__ | CollectionCourtDecision.__name__:
            return _get_debtcollection_request_details(file)

        case InfillDevelopmentCompensationAttachment.__name__:
            return _get_infilldevelopment_request_details(file)

        case InspectionAttachment.__name__:
            return _get_inspectionattachment_request_details(file)

        case LeaseAreaAttachment.__name__:
            return _get_leaseareaattachmment_request_details(file)

        case _:
            pytest.fail(f"POST payload not known for class {file_class.__name__}")


def _get_debtcollection_request_details(
    file: SimpleUploadedFile,
) -> dict:
    """
    ViewSet uses a MultiPartJsonParser.
    """
    lease = LeaseFactory()
    return {
        "data": json.dumps(
            {
                "lease": lease.pk,
            }
        ),
        "file": file,
    }


def _get_infilldevelopment_request_details(
    file: SimpleUploadedFile,
) -> dict:
    """
    ViewSet uses a MultiPartJsonParser.
    """
    idc_lease = InfillDevelopmentCompensationLeaseFactory()
    return {
        "data": json.dumps(
            {
                "infill_development_compensation_lease": idc_lease.pk,
            }
        ),
        "file": file,
    }


def _get_inspectionattachment_request_details(
    file: SimpleUploadedFile,
) -> dict:
    """
    ViewSet uses a MultiPartJsonParser.
    """
    inspection = InspectionFactory()
    return {
        "data": json.dumps(
            {
                "inspection": inspection.pk,
            }
        ),
        "file": file,
    }


def _get_leaseareaattachmment_request_details(
    file: SimpleUploadedFile,
) -> dict:
    """
    ViewSet uses a MultiPartJsonParser.
    """
    lease_area = LeaseAreaFactory()
    attachment_type = LeaseAreaAttachmentType.GEOTECHNICAL.value
    return {
        "data": json.dumps({"lease_area": lease_area.pk, "type": attachment_type}),
        "file": file,
    }


def _mock_scan_file_task_safe(scan_status_id: int) -> None:
    """
    Run virus scan with a mocked response for a safe file.
    """
    with patch("file_operations.models.filescan.requests.post") as mock_post:
        mock_post.return_value.status_code = http_status.HTTP_200_OK
        mock_post.return_value.json.return_value = {
            "success": True,
            "data": {
                "result": [
                    {
                        "name": "something",
                        "is_infected": False,
                        "viruses": [],
                    }
                ]
            },
        }
        _scan_file_task(scan_status_id)


def _mock_scan_file_task_error(scan_status_id: int) -> None:
    """
    Run virus scan with a mocked response for a failed scan.
    """
    with patch("file_operations.models.filescan.requests.post") as mock_post:
        mock_post.return_value.status_code = 500
        mock_post.return_value.json.return_value = {
            "success": False,
            "data": {},
        }
        _scan_file_task(scan_status_id)


def _mock_scan_file_task_unsafe(scan_status_id: int) -> None:
    """
    Run virus scan with a mocked response for an unsafe file.
    """
    with patch("file_operations.models.filescan.requests.post") as mock_post:
        mock_post.return_value.status_code = http_status.HTTP_200_OK
        mock_post.return_value.json.return_value = {
            "success": True,
            "data": {
                "result": [
                    {
                        "name": "something",
                        "is_infected": True,
                        "viruses": ["SomeVirus.exe"],
                    }
                ]
            },
        }
        _scan_file_task(scan_status_id)
