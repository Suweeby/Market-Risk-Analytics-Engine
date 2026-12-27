"""Tests for the corporate-action report downloader. None of them use the internet.

Run from the project root:  python -m pytest tests/test_download_actions.py
"""
from datetime import date

import pytest

from src.ingest import download as dl
from src.ingest import download_actions as da
from test_download import FakeResponse, FakeSession, make_zip

MONDAY, TUESDAY = date(2024, 10, 28), date(2024, 10, 29)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(dl.time, "sleep", lambda seconds: None)


def test_name_is_day_month_year():
    assert da.report_name(date(2024, 10, 28)) == "PR281024.zip"
    assert da.report_name(date(2021, 12, 1)) == "PR011221.zip"


def test_trading_days_come_from_the_stock_files_in_date_order(tmp_path):
    for day in (date(2025, 1, 2), date(2024, 7, 5), date(2025, 2, 1)):     # both formats, one Saturday
        dl.save(b"x", dl.local_path(day, "CM", tmp_path))
    dl.save(b"x", dl.local_path(date(2025, 3, 3), "FO", tmp_path))        # no stock file: ignored
    assert da.trading_days(tmp_path) == [date(2024, 7, 5), date(2025, 1, 2), date(2025, 2, 1)]


def test_reports_are_saved_and_a_second_run_asks_nse_for_nothing(tmp_path):
    session = FakeSession(lambda url: FakeResponse(200, make_zip()))
    assert da.download_reports([MONDAY, TUESDAY], tmp_path, session)["downloaded"] == [MONDAY, TUESDAY]
    assert session.urls[0] == da.REPORT_URL + "/PR281024.zip"
    assert (tmp_path / "pr" / "PR281024.zip").read_bytes() == make_zip()

    again = da.download_reports([MONDAY, TUESDAY], tmp_path, session)
    assert again["already on disk"] == [MONDAY, TUESDAY]
    assert len(session.urls) == 2


def test_a_missing_report_is_listed_and_the_rest_continue(tmp_path):
    session = FakeSession(lambda url: FakeResponse(404) if "281024" in url else FakeResponse(200, make_zip()))
    outcome = da.download_reports([MONDAY, TUESDAY], tmp_path, session)
    assert (outcome["no file"], outcome["downloaded"]) == ([MONDAY], [TUESDAY])


def test_an_error_page_is_a_failure_and_is_not_saved(tmp_path):
    session = FakeSession(lambda url: FakeResponse(200, b"<html>Access denied</html>"))
    assert da.download_reports([MONDAY], tmp_path, session)["failed"] == [MONDAY]
    assert not (tmp_path / "pr").exists()


def test_it_stops_when_nse_keeps_refusing(tmp_path):
    session = FakeSession(lambda url: FakeResponse(403))
    days = [date(2024, 10, day) for day in range(1, 20)]
    with pytest.raises(SystemExit, match="failures in a row"):
        da.download_reports(days, tmp_path, session)
    assert len({url for url in session.urls}) == dl.MAX_FAILURES_IN_A_ROW
