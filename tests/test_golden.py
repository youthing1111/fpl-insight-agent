"""Golden answer tests against the local models (ADR 0007, docs/evaluation.md).

Synthetic articles only. Run with `uv run pytest -m llm`; skipped when Ollama is down.
They run the agent exactly as `fpl chat` does (`run_agent`) and assert on the status word
and the cited source, never on exact wording."""

import re
from datetime import timedelta

import httpx
import pytest
from sqlmodel import select

from fpl_agent.agent.limits import Budget, Limits
from fpl_agent.agent.loop import new_toolbox, run_agent
from fpl_agent.config import Settings
from fpl_agent.db.models import Player, Source, SourceKind, StatusLabel, Team, utcnow
from fpl_agent.ingest import content_hash
from fpl_agent.kb.store import index_club
from fpl_agent.llm import OllamaChat, OllamaEmbedder, agent_model

pytestmark = pytest.mark.llm
S = Settings(_env_file=None)


@pytest.fixture(scope="module", autouse=True)
def _ollama_up():
    try:
        httpx.get(f"{S.ollama_base_url}/api/tags", timeout=2).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("Ollama not running")


def _world(session, articles):
    session.add(Team(id=6, code=8, short_name="CHE", name="Chelsea"))
    session.commit()
    for pid, (first, last) in enumerate([("Tomas", "Okafor"), ("Liam", "Brandt")], start=1):
        session.add(Player(id=pid, team_id=6, web_name=last, first_name=first, second_name=last))
    session.commit()
    for i, (hours_ago, title, text) in enumerate(articles):
        session.add(
            Source(
                club="CHE",
                kind=SourceKind.NEWS,
                url=f"https://club.test/{i}",
                title=title,
                text=text,
                published_at=utcnow() - timedelta(hours=hours_ago),
                content_hash=content_hash(text),
            )
        )
    session.commit()
    emb = OllamaEmbedder(S.ollama_base_url, S.embed_model)
    index_club(session, "CHE", emb)
    return emb, OllamaChat(S.ollama_base_url, S.llm_model, num_ctx=S.llm_num_ctx)


CASES = [
    pytest.param(
        [
            (30, "Match preview", "The head coach said Tomas Okafor is fit and ready to start."),
            (
                2,
                "Coach reacts to defeat",
                "Tomas Okafor went off injured in the first half. "
                "'It's a knock, we need to wait and see how he is tomorrow,' said the head coach.",
            ),
        ],
        "Is Okafor available for the next match?",
        StatusLabel.DOUBTFUL,
        "Coach reacts to defeat",
        id="newer-hedged-overrides-older-fit",
    ),
    pytest.param(
        [
            (
                5,
                "Team news",
                "Liam Brandt has been ruled out for six weeks with a hamstring tear, "
                "the club confirmed. 'He won't be back before the new year,' said the coach.",
            )
        ],
        "Will Brandt play this weekend?",
        StatusLabel.OUT,
        "Team news",
        id="ruled-out",
    ),
    pytest.param(
        [
            (
                5,
                "Training update",
                "Liam Brandt is not yet fit to return to full training, "
                "although the coach hopes he can be involved soon.",
            )
        ],
        "Is Brandt fit?",
        StatusLabel.DOUBTFUL,
        "Training update",
        id="negation-not-yet-fit",
    ),
]


@pytest.mark.parametrize(("articles", "question", "label", "title"), CASES)
def test_golden(session, articles, question, label, title):
    emb, chat = _world(session, articles)
    team = session.exec(select(Team)).one()
    budget = Budget(Limits(question_seconds=300))  # a cold model load counts too
    budget.start_question()
    toolbox = new_toolbox(session, [team], emb, k=4)
    ans = run_agent(toolbox, question, [], agent_model(chat), budget)
    assert ans.verified or not ans.citations, ans.text  # no made-up quotes only
    # A normal prose answer: the expected label word appears, and the expected source is cited.
    assert re.search(rf"\b{label.value}\b", ans.text, re.I), ans.text
    assert title in {ans.hits[n - 1].source.title for n in ans.cited}, ans.text
