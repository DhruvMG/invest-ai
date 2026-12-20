"""SEC client: header, retries, rate limit. httpx is mocked with respx; no network."""

import httpx
import pytest
import respx
from tenacity import wait_none

from invest_ai.config import MissingSettingError, Settings
from invest_ai.sources.sec_edgar import (
    COMPANYFACTS_URL,
    SUBMISSIONS_URL,
    TICKERS_URL,
    SecClient,
    SecError,
    TokenBucket,
)

UA = "Test Runner test@example.com"

# One shared httpx client: building one loads the CA bundle, which is slow.
# respx intercepts its requests, so nothing reaches the network.
HTTP = httpx.Client()


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client() -> SecClient:
    clock = FakeClock()
    limiter = TokenBucket(rate=10, clock=clock, sleep=clock.sleep)
    return SecClient(UA, http=HTTP, limiter=limiter, wait=wait_none())


@respx.mock
def test_sends_user_agent_and_returns_json() -> None:
    route = respx.get(TICKERS_URL).respond(json={"0": {"ticker": "AAPL"}})

    assert make_client().company_tickers() == {"0": {"ticker": "AAPL"}}
    assert route.calls.last.request.headers["User-Agent"] == UA


@respx.mock
def test_urls_pad_cik_to_ten_digits() -> None:
    facts = respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json").respond(
        json={"cik": 320193}
    )
    subs = respx.get("https://data.sec.gov/submissions/CIK0000320193.json").respond(json={})
    client = make_client()

    client.companyfacts(320193)
    client.submissions(320193)

    assert facts.called and subs.called
    assert COMPANYFACTS_URL.format(cik=1).endswith("CIK0000000001.json")
    assert SUBMISSIONS_URL.format(cik=1).endswith("CIK0000000001.json")


@respx.mock
@pytest.mark.parametrize("status", [429, 500, 503])
def test_retries_429_and_5xx_then_succeeds(status: int) -> None:
    route = respx.get(TICKERS_URL).mock(
        side_effect=[httpx.Response(status), httpx.Response(status), httpx.Response(200, json={})]
    )

    assert make_client().company_tickers() == {}
    assert route.call_count == 3


@respx.mock
def test_gives_up_after_three_attempts() -> None:
    route = respx.get(TICKERS_URL).respond(503)

    with pytest.raises(SecError, match="503"):
        make_client().company_tickers()
    assert route.call_count == 3


@respx.mock
def test_does_not_retry_404() -> None:
    route = respx.get(TICKERS_URL).respond(404)

    with pytest.raises(SecError):
        make_client().company_tickers()
    assert route.call_count == 1


@respx.mock
def test_rejects_non_object_json() -> None:
    respx.get(TICKERS_URL).respond(json=[1, 2])

    with pytest.raises(SecError, match="expected an object"):
        make_client().company_tickers()


def test_requires_user_agent() -> None:
    with pytest.raises(ValueError, match="User-Agent"):
        SecClient("  ")


def test_token_bucket_spaces_requests_at_ten_per_second() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=10, clock=clock, sleep=clock.sleep)

    for _ in range(21):
        bucket.acquire()

    # The first request goes at once; each later one waits 0.1 s.
    assert clock.sleeps == pytest.approx([0.1] * 20)
    assert clock.now == pytest.approx(2.0)


def test_token_bucket_does_not_sleep_when_requests_are_slow() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=10, clock=clock, sleep=clock.sleep)

    for _ in range(5):
        bucket.acquire()
        clock.now += 0.5

    assert clock.sleeps == []


@respx.mock
def test_every_request_goes_through_the_limiter() -> None:
    respx.get(TICKERS_URL).respond(503)
    clock = FakeClock()
    limiter = TokenBucket(rate=10, clock=clock, sleep=clock.sleep)
    client = SecClient(UA, http=HTTP, limiter=limiter, wait=wait_none())

    with pytest.raises(SecError):
        client.company_tickers()

    assert len(clock.sleeps) == 2  # 3 attempts: the 2nd and 3rd waited for a token


def test_missing_sec_user_agent_setting_is_explained() -> None:
    settings = Settings(_env_file=None, sec_user_agent=None)

    with pytest.raises(MissingSettingError, match="SEC_USER_AGENT is not set"):
        settings.require_sec_user_agent()
