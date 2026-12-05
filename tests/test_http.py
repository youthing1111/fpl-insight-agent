import httpx
import pytest
import respx

from fpl_agent.http import RobotsDisallowed


@respx.mock
def test_robots_disallow_blocks_request(polite):
    respx.get("https://club.test/robots.txt").respond(text="User-agent: *\nDisallow: /private\n")
    page = respx.get("https://club.test/private/page").respond(text="secret")
    with pytest.raises(RobotsDisallowed):
        polite.get("https://club.test/private/page")
    assert not page.called


@respx.mock
def test_missing_robots_allows(polite):
    respx.get("https://club.test/robots.txt").respond(status_code=404)
    respx.get("https://club.test/news").respond(text="ok")
    assert polite.get("https://club.test/news").text == "ok"


@respx.mock
def test_retries_transient_errors(polite):
    respx.get("https://club.test/robots.txt").respond(status_code=404)
    route = respx.get("https://club.test/news").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, text="ok")]
    )
    assert polite.get("https://club.test/news").text == "ok"
    assert route.call_count == 2


@respx.mock
def test_raises_on_client_error(polite):
    respx.get("https://club.test/robots.txt").respond(status_code=404)
    respx.get("https://club.test/gone").respond(status_code=404)
    with pytest.raises(httpx.HTTPStatusError):
        polite.get("https://club.test/gone")
