"""Option keys shared by the service layer and the engines."""

from __future__ import annotations

from hulansiao.core import options


def test_service_url_round_trip_strips_trailing_slash() -> None:
    values = {options.service_key("crossref"): "https://api.crossref.example/ "}
    assert options.service_key("crossref") == "service.crossref"
    assert options.service_url(values, "crossref") == "https://api.crossref.example"


def test_missing_or_blank_service_url_means_do_not_call() -> None:
    assert options.service_url({}, "openalex") is None
    assert options.service_url({options.service_key("openalex"): "  "}, "openalex") is None
