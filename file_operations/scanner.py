import uuid
from typing import BinaryIO

import requests
from django.conf import settings
from rest_framework import status as http_status

from file_operations.errors import FileScanError
from file_operations.types import PlattaClamAvResponse, PlattaClamAvResult


def scan_file(file: bytes | BinaryIO) -> PlattaClamAvResult:
    obfuscated_filename = str(uuid.uuid4())

    response = requests.post(
        settings.FILE_SCAN_SERVICE_URL,
        files={"FILES": (obfuscated_filename, file)},
    )
    if response.status_code != http_status.HTTP_200_OK:
        raise FileScanError(
            f"Response from filescan service was not 200: {response.status_code}"
        )

    response_dict: PlattaClamAvResponse = response.json()
    if not response_dict.get("success", False):
        raise FileScanError(f"Scanning service failed: {response_dict}")

    try:
        return response_dict.get("data", {}).get("result", [])[0]
    except TypeError:
        raise FileScanError(
            f"Response from filescan service did not contain a result: {response_dict}"
        )
