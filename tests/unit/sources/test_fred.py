"""FRED client, mocked with respx."""

from datetime import date

import httpx
import pytest
import respx
from tenacity import wait_none

from invest_ai.sources.fred import OBSERVATIONS_URL, FredClient, FredError, parse_observations

HTTP = httpx.Client()  # shared: building a client loads the CA bundle, which is slow


def client() -> FredClient:
    return FredClient("test-key", http=HTTP, wait=wait_none())


def test_parse_observations_skips_missing_days() -> None:
    payload = {
        "observations": [
            {"date": "2026-12-18", "value": "4.98"},
            {"date": "2026-12-19", "value": "."},  # holiday
            {"date": "2026-12-22", "value": "5.02"},
        ]
    }

    obs = parse_observations(payload)

    assert [(o.day, o.value) for o in obs] == [
        (date(2026, 12, 18), 0.0498),
        (date(2026, 12, 22), 0.0502),
    ]


@respx.mock
def test_observations_request() -> None:
    route = respx.get(OBSERVATIONS_URL).respond(
        json={"observations": [{"date": "2026-12-22", "value": "5.02"}]}
    )

    obs = client().observations(date(2026, 12, 1))

    params = route.calls.last.request.url.params
    assert params["series_id"] == "DGS10"
    assert params["observation_start"] == "2026-12-01"
    assert params["file_type"] == "json"
    assert obs[0].value == pytest.approx(0.0502)


@respx.mock
def test_retries_then_fails_without_leaking_the_key() -> None:
    route = respx.get(OBSERVATIONS_URL).respond(503)

    with pytest.raises(FredError) as info:
        client().observations(date(2026, 12, 1))

    assert route.call_count == 3
    assert "test-key" not in str(info.value)
