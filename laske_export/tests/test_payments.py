import datetime
import logging
import os
import tempfile
from decimal import Decimal
from unittest.mock import MagicMock, Mock

import pytest
from django.conf import settings

from laske_export.management.commands import get_payments_from_laske
from laske_export.models import LaskePaymentsLog


@pytest.mark.django_db
def test_unimported_files(monkeypatch):
    test_files = [
        "MR_OUT_ID256_8000_20190923_014512.TXT",
        "MR_OUT_ID256_8000_20191002_014527.TXT",
        "MR_OUT_ID256_8000_20191011_014517.TXT",
    ]
    laske_command = get_payments_from_laske.Command()
    with tempfile.TemporaryDirectory() as directory:
        temp_payments_path = f"{directory}/payments"
        monkeypatch.setattr(
            settings, "LASKE_PAYMENTS_IMPORT_LOCATION", temp_payments_path
        )
        os.mkdir(temp_payments_path)
        for test_file in test_files:
            with open(f"{temp_payments_path}/{test_file}", "w") as f:
                f.write("")
        files = laske_command.find_unimported_files()
        assert len(files) == 2
        assert not any(
            "MR_OUT_ID256_8000_20191011_014517.TXT" in file for file in files
        )


@pytest.mark.django_db
def test_parse_date():
    laske_command = get_payments_from_laske.Command()
    parse_date = laske_command.parse_date
    assert parse_date("190923") == datetime.date(year=2019, month=9, day=23)
    assert parse_date("001301") is None, "Should not accept month 13"
    assert parse_date("") is None
    assert parse_date("000000") is None, "Should not accept empty dates"
    assert parse_date("12121211") is None, "Should not accept too long date"
    assert parse_date("abcabc") is None, "Should not accept characters"


@pytest.mark.django_db
def test_get_payment_date():
    laske_command = get_payments_from_laske.Command()
    get_payment_date = laske_command.get_payment_date
    invoice_number = "74028375984265982364"

    value_date = "190923"
    date_of_entry = "230301"
    assert get_payment_date(value_date, date_of_entry, invoice_number) == datetime.date(
        year=2019, month=9, day=23
    ), "Should pick value_date"

    value_date = "190923"
    date_of_entry = "000000"
    assert get_payment_date(value_date, date_of_entry, invoice_number) == datetime.date(
        year=2019, month=9, day=23
    ), "Should pick value_date"

    value_date = "000000"
    date_of_entry = "230301"
    assert get_payment_date(value_date, date_of_entry, invoice_number) == datetime.date(
        year=2023, month=3, day=1
    ), "Should pick date_of_entry"

    value_date = "000000"
    date_of_entry = "000000"
    assert (
        get_payment_date(value_date, date_of_entry, invoice_number) is None
    ), "Should pick nothing"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "subject_to_vat, duplicate", [(False, False), (True, False), (True, True)]
)
def test_process_file_payments(tmp_path, monkeypatch, subject_to_vat, duplicate):
    filename = tmp_path / "MR_OUT_payments.txt"
    payment_line = (
        "3"
        + " " * 14
        + "230301"
        + "230302"
        + "288123".ljust(16)
        + "123".zfill(20)
        + " " * 14
        + "00000124"
        + "00"
        + " " * 3
    )
    filename.write_text(payment_line + "\n", encoding="latin-1")

    invoice = Mock()
    invoice.lease.is_subject_to_vat = subject_to_vat
    invoice.payments.filter.return_value.exists.return_value = duplicate
    vat = invoice.get_vat_if_subject_to_vat.return_value
    vat.percent = Decimal("24")
    vat.calculate_amount_without_vat.return_value = Decimal("100.00")
    monkeypatch.setattr(
        get_payments_from_laske.Invoice.objects, "get", Mock(return_value=invoice)
    )
    create_payment = Mock()
    monkeypatch.setattr(
        get_payments_from_laske.InvoicePayment.objects, "create", create_payment
    )
    add_payment = Mock()
    monkeypatch.setattr(
        LaskePaymentsLog.payments.related_manager_cls, "add", add_payment
    )

    get_payments_from_laske.Command().process_file(str(filename))

    log_entry = LaskePaymentsLog.objects.get(filename=filename.name)
    assert log_entry.is_finished
    assert log_entry.ended_at is not None
    expected_amount = Decimal("100.00") if subject_to_vat else Decimal("124.00")
    invoice.payments.filter.assert_called_once_with(
        paid_amount=expected_amount, paid_date=datetime.date(2023, 3, 2)
    )
    if duplicate:
        create_payment.assert_not_called()
        add_payment.assert_not_called()
        invoice.update_amounts.assert_not_called()
    else:
        create_payment.assert_called_once_with(
            invoice=invoice,
            paid_amount=expected_amount,
            paid_date=datetime.date(2023, 3, 2),
            filing_code="288123",
        )
        add_payment.assert_called_once_with(create_payment.return_value)
        invoice.update_amounts.assert_called_once()


@pytest.mark.django_db
def test_process_file_read_error_leaves_log_unfinished(tmp_path, monkeypatch, caplog):
    command = get_payments_from_laske.Command()
    filename = tmp_path / "MR_OUT_payments.txt"
    error = UnicodeDecodeError("latin-1", b"", 0, 1, "test error")
    monkeypatch.setattr(command, "get_payment_lines_from_file", Mock(side_effect=error))

    command.process_file(str(filename))

    log_entry = LaskePaymentsLog.objects.get(filename=filename.name)
    assert not log_entry.is_finished
    assert log_entry.ended_at is None
    assert any(
        record.exc_info and record.exc_info[1] is error for record in caplog.records
    )


@pytest.mark.parametrize("download_fails", [False, True])
def test_download_payments_logs_result(monkeypatch, caplog, download_fails):
    manager = MagicMock()
    error = RuntimeError("connection failed")
    if download_fails:
        manager.__enter__.side_effect = error
    else:
        manager.__enter__.return_value.listdir_attr.return_value = []
    monkeypatch.setattr(
        get_payments_from_laske.sftp_manager, "SFTPManager", Mock(return_value=manager)
    )
    monkeypatch.setattr(settings, "LASKE_SERVERS", {"payments": {"directory": "/"}})

    with caplog.at_level(logging.INFO, logger=get_payments_from_laske.__name__):
        get_payments_from_laske.Command().download_payments()

    assert "Connecting to the Laske payments server" in caplog.text
    if download_fails:
        assert "Error with the Laske payments server" in caplog.text
        assert "Finished downloading Laske payment files." not in caplog.text
        assert any(
            record.exc_info and record.exc_info[1] is error for record in caplog.records
        )
    else:
        assert "Finished downloading Laske payment files." in caplog.text


def test_import_sftp(monkeypatch, mock_sftp):
    """Test mocked SFTP import, does not raise errors."""

    with tempfile.TemporaryDirectory() as directory:
        monkeypatch.setattr(settings, "LASKE_PAYMENTS_IMPORT_LOCATION", directory)
        monkeypatch.setattr(
            settings,
            "LASKE_SERVERS",
            {
                "payments": {
                    "host": "localhost",
                    "port": 22,
                    "username": "testuser",
                    "password": "testpass",
                    "directory": "/",
                    "key_type": "rsa",
                    "key": b"AAAAB3NzaC1yc2EAAAADAQABAAABgQCwd76MQfUDhAm7mkKNjT1LEsIdd4Xcx690jGm"
                    + b"p2dDQZz3z3fUZoAOdZDsVlbAOY5JkiERgs54I01Rgfjw3ns66jaZdE7CO0xGLnqM8peVm72m7"
                    + b"GBCAx8LR5oMJGETrcqcIEl7z6rAKP0Xml+TdwXVhPVH+kdnxfhL/51l0u+GZ50nL0FkGBbmAq"
                    + b"uY99dPzDg3SjgFKI+FkpctsjDjtCkq7JKJDALk+spKq2arZ1QZVonyMa6N/S87d8gECscSnJn"
                    + b"ZxuY1JCXj6KyiVq5NuTSR03YcLh2wrTS9VaU5ttu3lSUxBMWX9weSZwCzrD9xejYqTv2YNTms"
                    + b"Zb0U1nwyoiHIA8Iq3sA65UxQ/bODcVQBGvmyM3+TFoZr5pkq07i9jEWHNbZynkTHJSjI5T8fE"
                    + b"dIvBw3bmnFYDs4ZudxiF5Y5ZIsbtitQef/vh15npOgC5mpy5BPxlrYFr1PGynDbry4NFPJDBA"
                    + b"Q2YrPSTLkQl+Y+2hWJhbnCDLwQLm1PbYOCG/os= test@example.com",
                }
            },
        )
        laske_command = get_payments_from_laske.Command()
        laske_command.download_payments()
