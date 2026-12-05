import httpx
import pytest
import respx

from fpl_agent.config import Settings
from fpl_agent.doctor import Status, check_db, check_fpl_api, check_langfuse, check_ollama

BOOTSTRAP = {
    "teams": [{"id": 7, "name": "Chelsea", "short_name": "CHE"}],
    "elements": [{"id": 1, "team": 7}, {"id": 2, "team": 7}, {"id": 3, "team": 1}],
}


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path, LANGFUSE_HOST=None)


@pytest.fixture
def client():
    with httpx.Client() as c:
        yield c


@respx.mock
def test_ollama_ok_and_vision_missing(settings, client):
    respx.get(f"{settings.ollama_base_url}/api/tags").respond(
        json={"models": [{"name": settings.llm_model}, {"name": settings.embed_model}]}
    )
    results = {r.name: r.status for r in check_ollama(settings, client)}
    assert results == {
        "ollama": Status.OK,
        "llm model": Status.OK,
        "embed model": Status.OK,
        "vision model": Status.WARN,
    }


@respx.mock
def test_ollama_unreachable(settings, client):
    respx.get(f"{settings.ollama_base_url}/api/tags").mock(side_effect=httpx.ConnectError("boom"))
    [result] = check_ollama(settings, client)
    assert result.status is Status.FAIL


@respx.mock
def test_fpl_api_finds_club(settings, client):
    respx.get(f"{settings.fpl_api_base}/bootstrap-static/").respond(json=BOOTSTRAP)
    result = check_fpl_api(settings, client)
    assert result.status is Status.OK
    assert "Chelsea" in result.detail and "2 players" in result.detail


@respx.mock
def test_fpl_api_unknown_club(settings, client):
    respx.get(f"{settings.fpl_api_base}/bootstrap-static/").respond(json=BOOTSTRAP)
    result = check_fpl_api(settings.model_copy(update={"default_club": "XXX"}), client)
    assert result.status is Status.FAIL


def test_db_created(settings):
    assert check_db(settings).status is Status.OK
    assert settings.db_path.exists()


def test_langfuse_disabled_is_warning(settings, client):
    assert check_langfuse(settings, client).status is Status.WARN
