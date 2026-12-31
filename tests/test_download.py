"""Tests for the downloader. None of them use the internet.

Run from the project root:  python -m pytest
"""
import io
import zipfile
from datetime import date

import pytest
import requests

from src.ingest import download as dl


def make_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("bhav.csv", "SYMBOL,CLOSE\nRELIANCE,2900\n")
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, status_code, content=b""):
        self.status_code = status_code
        self.content = content


class FakeSession:
    """Stands in for NSE: 'answer' decides the reply to each URL."""

    def __init__(self, answer):
        self.answer = answer
        self.urls = []

    def get(self, url, timeout):
        self.urls.append(url)
        reply = self.answer(url)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(dl.time, "sleep", lambda seconds: None)


# ---------- URLs ----------

@pytest.mark.parametrize("day, segment, ending", [
    (date(2023, 7, 3), "CM", "/historical/EQUITIES/2023/JUL/cm03JUL2023bhav.csv.zip"),
    (date(2023, 7, 3), "FO", "/historical/DERIVATIVES/2023/JUL/fo03JUL2023bhav.csv.zip"),
    (date(2025, 11, 14), "CM", "/cm/BhavCopy_NSE_CM_0_0_0_20251114_F_0000.csv.zip"),
    (date(2025, 11, 14), "FO", "/fo/BhavCopy_NSE_FO_0_0_0_20251114_F_0000.csv.zip"),
    (date(2024, 7, 5), "CM", "/historical/EQUITIES/2024/JUL/cm05JUL2024bhav.csv.zip"),  # last legacy day
    (date(2024, 7, 8), "CM", "/cm/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"),      # first UDiFF day
])
def test_build_url(day, segment, ending):
    assert dl.build_url(day, segment) == dl.BASE_URL + ending


def test_build_url_rejects_unknown_segment():
    with pytest.raises(ValueError):
        dl.build_url(date(2023, 7, 3), "XX")


# ---------- dates and reasons ----------

def test_date_range_includes_both_ends_and_weekends():
    days = dl.date_range(date(2025, 1, 31), date(2025, 2, 3))
    assert [d.day for d in days] == [31, 1, 2, 3]


def test_missing_reason():
    assert dl.missing_reason(date(2025, 11, 16), False) == dl.WEEKEND
    assert dl.missing_reason(date(2024, 8, 15), False) == dl.HOLIDAY
    assert dl.missing_reason(date(2024, 8, 14), True) == dl.GAP


def test_only_old_holidays_and_weekends_are_settled():
    row = {"trade_date": "2024-08-15", "reason": dl.HOLIDAY, "checked_on": "2024-08-22"}
    assert dl.is_settled(row)
    assert not dl.is_settled({**row, "checked_on": "2024-08-16"})    # may just be late
    assert not dl.is_settled({**row, "reason": dl.GAP})
    assert not dl.is_settled({**row, "reason": "FAILED: HTTP 403"})
    assert not dl.is_settled(None)


# ---------- fetching ----------

def test_fetch_retries_then_succeeds():
    content = make_zip()            # only once: a zip holds the time it was made
    replies = iter([requests.Timeout(), FakeResponse(503), FakeResponse(200, content)])
    session = FakeSession(lambda url: next(replies))
    assert dl.fetch(session, "url") == content
    assert len(session.urls) == 3


def test_fetch_does_not_retry_a_404():
    session = FakeSession(lambda url: FakeResponse(404))
    assert dl.fetch(session, "url") is None
    assert len(session.urls) == 1


def test_fetch_rejects_a_web_page_pretending_to_be_a_file():
    session = FakeSession(lambda url: FakeResponse(200, b"<html>Access denied</html>"))
    with pytest.raises(dl.DownloadFailed, match="not a valid zip"):
        dl.fetch(session, "url")


# ---------- whole runs, saving into a temporary folder ----------

def test_second_run_asks_for_nothing(tmp_path):
    """One trading day and a weekend: run 2 must not contact NSE at all."""
    def answer(url):
        weekend = "20250208" in url or "20250209" in url
        return FakeResponse(404) if weekend else FakeResponse(200, make_zip())

    first, second = FakeSession(answer), FakeSession(answer)
    start, end = date(2025, 2, 7), date(2025, 2, 9)
    counts = dl.download_range(start, end, tmp_path, first)
    assert (counts["downloaded"], counts["no file"]) == (2, 4)

    counts = dl.download_range(start, end, tmp_path, second)
    assert (counts["already on disk"], counts["no file"]) == (2, 4)
    assert second.urls == []
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.parametrize("absent, present", [("CM", "FO"), ("FO", "CM")])
def test_one_missing_segment_is_logged_as_a_gap(tmp_path, absent, present):
    session = FakeSession(lambda url: FakeResponse(404) if f"NSE_{absent}" in url
                          else FakeResponse(200, make_zip()))
    dl.download_range(date(2025, 2, 7), date(2025, 2, 7), tmp_path, session)
    log = dl.read_log(tmp_path / "missing_dates.csv")
    assert list(log) == [("2025-02-07", absent)]
    assert log[("2025-02-07", absent)]["reason"] == dl.GAP


def test_found_file_leaves_the_log(tmp_path):
    day = date(2025, 2, 7)
    dl.download_range(day, day, tmp_path, FakeSession(lambda url: FakeResponse(403)))
    assert len(dl.read_log(tmp_path / "missing_dates.csv")) == 2
    dl.download_range(day, day, tmp_path, FakeSession(lambda url: FakeResponse(200, make_zip())))
    assert dl.read_log(tmp_path / "missing_dates.csv") == {}


def test_stops_after_repeated_refusals_but_keeps_the_log(tmp_path):
    session = FakeSession(lambda url: FakeResponse(403))
    with pytest.raises(SystemExit, match="failures in a row"):
        dl.download_range(date(2025, 2, 3), date(2025, 2, 28), tmp_path, session)
    log = dl.read_log(tmp_path / "missing_dates.csv")
    assert len(log) == dl.MAX_FAILURES_IN_A_ROW
    assert all(row["reason"] == "FAILED: HTTP 403" for row in log.values())
