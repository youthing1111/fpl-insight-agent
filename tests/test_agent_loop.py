"""The agent loop with a scripted model: tools, limits, history and the cited answer (the
agent's own final reply)."""

import json
from datetime import timedelta
from itertools import count

import pytest
from kb_fakes import FakeEmbedder, as_text
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from test_kb import INJURY, PREVIEW, _setup, _source

from fpl_agent.agent.limits import Budget, LimitReached, Limits
from fpl_agent.agent.loop import REPLY_TOKENS, Turn, _tokens, new_toolbox, run_agent
from fpl_agent.agent.tools import ToolError
from fpl_agent.db.models import Player, Team, utcnow
from fpl_agent.kb.store import index_club

ANSWER = {
    "citations": [{"source": 1, "quote": "It's a knock and we need to wait until tomorrow"}],
    "players": [{"player": "Caicedo", "label": "doubtful"}],
    "answer": "Doubtful: a knock, assessed tomorrow [1].",
}
ROLES = {"system": "system", "human": "user", "ai": "assistant", "tool": "tool"}
_ids = count()


def call(name, **args):
    return {"name": name, "args": args, "id": f"call_{next(_ids)}", "type": "tool_call"}


def as_dicts(messages) -> list[dict]:
    """LangChain messages as {role, content, tool_calls} for assertions."""
    return [
        {
            "role": ROLES[m.type],
            "content": m.text,
            "tool_calls": getattr(m, "tool_calls", []),
        }
        for m in messages
    ]


class ScriptedChat(BaseChatModel):
    """Replies in order (a list of tool calls, or the final answer text); a call without
    tools (after the tool budget or research time is spent) always gets ANSWER."""

    model: str = "fake-llm"
    research: list = Field(default_factory=list)
    answer: dict = Field(default_factory=lambda: ANSWER)
    calls: list = Field(default_factory=list)
    num_ctx: int = 8192
    on_call: object = None

    def __init__(self, research: list, answer: dict = ANSWER, **kw) -> None:
        super().__init__(research=list(research), answer=answer, calls=[], **kw)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[t.name for t in tools], **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, tools=None, **kw) -> ChatResult:
        if self.on_call:
            self.on_call()
        self.calls.append({"messages": as_dicts(messages), "tools": tools})
        if tools is None:  # the forced final answer (research calls always offer tools)
            msg = AIMessage(as_text(self.answer), usage_metadata=_usage(40, 900))
        else:
            step = self.research.pop(0) if self.research else "Done."
            if isinstance(step, list):
                msg = AIMessage("", tool_calls=step, usage_metadata=_usage(10, 300))
            else:
                msg = AIMessage(step, usage_metadata=_usage(10, 300))
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _usage(out: int, inp: int) -> dict:
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}


@pytest.fixture
def world(session):
    _setup(session)
    _source(session, "https://club.test/a", INJURY, "Coach on Caicedo")
    _source(session, "https://club.test/b", PREVIEW, "Match preview", hours_ago=12)
    emb = FakeEmbedder()
    index_club(session, "CHE", emb)
    return session, session.get(Team, 6), emb


def _run(world, chat, question="Is Caicedo fit?", history=(), limits=None):
    session, team, emb = world
    budget = Budget(limits or Limits())
    budget.start_question()
    steps: list[str] = []
    toolbox = new_toolbox(session, [team], emb)
    ans = run_agent(toolbox, question, list(history), chat, budget, on_step=steps.append)
    return ans, steps, budget, toolbox


def test_tools_then_cited_answer(world):
    chat = ScriptedChat(
        [
            [call("query_db", kind="player", player="caicedo")],
            [call("retrieve", query="Caicedo", player="Caicedo")],  # no article names him
            [call("retrieve", query="midfielder knock", club="Chelsea")],
            'Caicedo is doubtful: "It\'s a knock and we need to wait until tomorrow".',
        ]
    )
    ans, steps, budget, _ = _run(world, chat)
    assert not ans.direct
    assert [c.quote for c in ans.verified] == [ANSWER["citations"][0]["quote"]]
    assert steps[0].startswith("→ query_db(kind='player', player='caicedo') · Caicedo")
    assert "· 0 excerpts" in steps[1]  # the player filter only keeps chunks naming him
    assert "· CHE · 2 excerpts, 2 new" in steps[2]
    assert budget.tool_calls == 3
    assert budget.tokens_used == 4 * 310  # 4 calls, no separate answer call
    assert len(chat.calls) == 4 and all(c["tools"] for c in chat.calls)
    tool_msgs = [m for m in chat.calls[3]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"].splitlines()[1].startswith("[1] Caicedo: FPL")
    assert "FPL editors, not a club quote" in tool_msgs[0]["content"]
    no_hits = tool_msgs[1]["content"]  # nothing names him, but FPL's note for him comes along
    assert (
        no_hits.startswith("Chelsea.")
        and "No excerpts found." in no_hits
        and "[1] Caicedo: FPL doubtful" in no_hits
    )
    assert "[2] " in tool_msgs[2]["content"] and "(published " in tool_msgs[2]["content"]
    assert ans.hits[0].source.title == "FPL status note: Caicedo"  # numbered like excerpts
    assert len(ans.hits) == 3


def test_bad_tool_calls_return_errors_to_the_model(world):
    chat = ScriptedChat(
        [
            [call("delete_everything"), call("query_db", kind="sql", player="x")],
            [call("retrieve", query="Caicedo", player="Messi")],
            "Done.",
        ]
    )
    _, steps, _, _ = _run(world, chat)
    assert "error: unknown tool 'delete_everything'" in steps[0]
    assert "error: kind must be one of" in steps[1]
    assert "error: no current Premier League player matches 'Messi'" in steps[2]
    tool_msgs = [m["content"] for m in chat.calls[2]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0].startswith("Error: unknown tool")


def test_tool_limit_ends_research_and_still_answers(world):
    many = [call("retrieve", query=f"q{i}", club="CHE") for i in range(3)]
    chat = ScriptedChat([many, many])
    ans, steps, budget, _ = _run(world, chat, limits=Limits(tool_calls_per_question=4))
    assert budget.tool_calls == 4
    assert any("Tool limit reached (4 calls)" in s for s in steps)
    assert ans.verified


def test_no_tool_call_means_out_of_scope_and_a_free_reply(world):
    chat = ScriptedChat(["Hi! I can help with Chelsea team news and FPL."])
    ans, steps, budget, toolbox = _run(world, chat, question="hi")
    assert ans.direct and ans.text == "Hi! I can help with Chelsea team news and FPL."
    assert not ans.citations and not toolbox.evidence.hits
    assert len(chat.calls) == 1  # no answer step
    assert steps == []
    assert budget.tokens_used == 310


def test_history_keeps_tool_calls_and_results(world):
    first = ScriptedChat([[call("retrieve", query="Caicedo knock")], "Done."])
    ans, *_ = _run(world, first, question="Who is doubtful?")
    assert [m.type for m in ans.trace] == ["ai", "tool"]  # the call, its result
    assert ans.question.startswith("Who is doubtful?\n\n[Names found by code")
    turn = Turn(ans.question, "Caicedo is doubtful with a knock [1].", ans.trace)

    chat = ScriptedChat([[call("retrieve", query="James", club="CHE")], "Done."])
    _run(world, chat, question="and James?", history=[turn])
    sent = chat.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert sent[2]["tool_calls"][0]["name"] == "retrieve"
    assert sent[3]["content"] == ans.trace[1].text  # the earlier excerpts, in full
    assert sent[4]["content"].startswith("Caicedo is doubtful")
    assert sent[1]["content"] == first.calls[0]["messages"][1]["content"]  # as first sent
    assert sent[-1]["content"].startswith("and James?\n\n[Names found by code")


def test_history_questions_get_the_think_switch_the_template_gave_them():
    from types import SimpleNamespace

    from fpl_agent.agent.loop import think_switch

    turn = Turn("how about raya", "Doubtful [1].")
    assert turn.messages(think_switch(SimpleNamespace(reasoning=False)))[0].text == (
        "how about raya /no_think"
    )
    assert think_switch(SimpleNamespace(reasoning=True)) == " /think"
    assert think_switch(object()) == ""  # think not sent: the template adds nothing


def test_oldest_whole_turns_are_dropped_to_fit_the_context(world):

    def big():
        c = call("retrieve", query="x", club="CHE")
        return [
            AIMessage("", tool_calls=[c]),
            ToolMessage("x" * 3000, tool_call_id=c["id"], name="retrieve"),  # ~1000 tokens
        ]

    history = [Turn(f"q{i}", f"a{i}", big()) for i in range(5)]
    roomy = ScriptedChat(["Hi."])
    _run(world, roomy, question="hi", history=history[:1])
    sent0 = roomy.calls[0]["messages"]
    base = int(sum(len(m["content"]) + len('""') + 16 for m in (sent0[0], sent0[-1])) / 3.5)
    room = REPLY_TOKENS + base + 2 * _tokens(history[0].messages()) + 5  # 2 turns fit
    chat = ScriptedChat(["Hi."], num_ctx=room)
    _run(world, chat, question="hi", history=history)
    sent = chat.calls[0]["messages"]
    questions = [m["content"] for m in sent if m["role"] == "user"]
    assert [q.split("\n")[0] for q in questions] == [
        "q3",
        "q4",
        "hi",
    ]  # oldest dropped first, newest kept
    # Whole turns only: every tool result still follows its call, every turn has its answer.
    assert [m["role"] for m in sent[1:-1]] == ["user", "assistant", "tool", "assistant"] * 2


def test_time_limit_propagates(world):
    session, team, emb = world
    clock = [0.0]
    budget = Budget(Limits(question_seconds=10), clock=lambda: clock[0])
    budget.start_question()

    def tick():
        clock[0] += 11

    slow = ScriptedChat([[call("retrieve", query="knock", club="CHE")]], on_call=tick)
    with pytest.raises(LimitReached) as exc:
        run_agent(new_toolbox(session, [team], emb), "Is Caicedo fit?", [], slow, budget)
    assert exc.value.kind == "time"


def test_partial_player_names_are_expanded(world):
    session, team, emb = world
    toolbox = new_toolbox(session, [team], emb)
    assert toolbox.expand_names("should i buy cai") == "should i buy cai Caicedo"
    assert toolbox.expand_names("Caicedo knock") == "Caicedo knock"  # already a full name
    assert toolbox.expand_names("the knock") == "the knock"  # stop words and non-names
    _, summary = toolbox.retrieve("cai")
    assert summary.startswith("CHE · searched 'cai Caicedo' · ")


def test_agent_model_sends_think_false_and_the_clients_num_ctx():
    """`think` omitted makes qwen3:8b think (~10x slower); another `num_ctx` reloads it."""
    import httpx
    import respx

    from fpl_agent.llm import OllamaChat, agent_model

    done = {"model": "qwen3:8b", "message": {"role": "assistant", "content": "ok"}, "done": True}
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://ollama/api/chat").mock(
            return_value=httpx.Response(200, text=json.dumps(done) + "\n")
        )
        client = OllamaChat("http://ollama", "qwen3:8b", num_ctx=6144)
        agent_model(client).invoke("hi")
    body = json.loads(route.calls[0].request.content)
    assert body["think"] is False
    assert body["options"]["num_ctx"] == 6144
    assert body["model"] == "qwen3:8b"


def test_tracing_is_off_without_langfuse_settings():
    from fpl_agent.config import Settings
    from fpl_agent.tracing import langfuse_callbacks

    assert langfuse_callbacks(Settings(_env_file=None, LANGFUSE_HOST=None)) == ([], "")


def test_tracing_is_off_with_a_note_when_langfuse_is_down():
    """Configured but stopped (e.g. after the idle stop): no exporter, so no connection
    errors printed into the chat."""
    import httpx
    import respx

    from fpl_agent.config import Settings
    from fpl_agent.tracing import langfuse_callbacks

    settings = Settings(
        _env_file=None,
        LANGFUSE_HOST="http://langfuse.test",
        LANGFUSE_PUBLIC_KEY="pk-lf-x",
        LANGFUSE_SECRET_KEY="sk-lf-x",
    )
    with respx.mock() as mock:
        mock.get("http://langfuse.test/api/public/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        callbacks, note = langfuse_callbacks(settings, httpx.Client())
    assert callbacks == []
    assert "tracing off" in note


def test_reply_without_a_verified_quote_is_still_shown(world):
    """ADR 0015: no withholding in chat; the made-up span just loses its quote marks."""
    made_up = 'Caicedo is doubtful: "he will definitely miss the next three games" [1].'
    chat = ScriptedChat([[call("retrieve", query="Caicedo knock")], made_up])
    ans, *_ = _run(world, chat)
    assert not ans.verified
    assert ans.text.startswith("Caicedo is doubtful: he will definitely miss")
    assert '"' not in ans.text


# --- several clubs (ADR 0017) --------------------------------------------------------------


@pytest.fixture
def league(world):
    """Chelsea (Caicedo, Delap, Reece James) and Leeds (Daniel James, Aaronson)."""
    session, che, emb = world
    session.add(Team(id=11, code=2, short_name="LEE", name="Leeds"))
    session.commit()
    session.add(Player(id=3, team_id=6, web_name="James", first_name="Reece", second_name="James"))
    session.add(
        Player(id=4, team_id=11, web_name="James", first_name="Daniel", second_name="James")
    )
    session.add(
        Player(id=5, team_id=11, web_name="Aaronson", first_name="Brenden", second_name="Aaronson")
    )
    session.commit()
    src = _source(session, "https://leeds.test/a", LEEDS, "Leeds team news")
    src.club = "LEE"
    session.add(src)
    session.commit()
    index_club(session, "LEE", emb)
    kickoff = utcnow() - timedelta(hours=5)
    matches = {11: (kickoff, "Last match (already played): Leeds 1-1 Chelsea.")}
    return new_toolbox(session, [che, session.get(Team, 11)], emb, matches=matches)


LEEDS = "Aaronson trained fully this week and the head coach said he is ready to start."


def test_the_club_comes_from_the_argument_or_the_players_named(league):
    text, summary = league.retrieve("Aaronson fitness")  # a Leeds player: Leeds news
    assert summary.startswith("LEE · ")
    assert text.startswith("Leeds. Last match (already played): Leeds 1-1 Chelsea.")
    assert "Leeds team news (published " in text and ", after the last match)" in text
    _, summary = league.retrieve("midfielder knock", club="chelsea")
    assert summary.startswith("CHE · 2 excerpts")
    _, summary = league.retrieve("injury news at Leeds")  # a club name in the query
    assert summary.startswith("LEE · ")
    assert league.find_team("Leeds United").short_name == "LEE"


def test_unclear_club_is_an_error_never_a_guess(league):
    with pytest.raises(ToolError, match=r"no club or current player .* Pass 'club'"):
        league.retrieve("who is injured?")
    with pytest.raises(ToolError, match=r"Reece James \(Chelsea\), Daniel James \(Leeds\)"):
        league.retrieve("James fitness")  # shared surname, no club
    with pytest.raises(ToolError, match=r"several clubs: .*Caicedo.*Aaronson"):
        league.retrieve("Caicedo or Aaronson?")
    with pytest.raises(ToolError, match="unknown club 'Barcelona'"):
        league.retrieve("news", club="Barcelona")
    with pytest.raises(ToolError, match="kind='injuries' needs 'club'"):
        league.query_db("injuries")
    _, summary = league.retrieve("James fitness", club="LEE")  # the club settles it
    assert summary.startswith("LEE · ")
    assert league.find_player("Reece James").id == 3  # a full name is unique
    text, _ = league.query_db("player", player="James", club="Leeds")
    assert text.startswith("Daniel James (James), Leeds")


def test_names_note_lists_what_code_found(league):
    from fpl_agent.agent.resolve import names_note

    assert "player Moisés Caicedo Corozo (Caicedo), Chelsea (exact)" in names_note(
        "Is Caicedo fit?", league
    )
    note = names_note("James fitness", league)  # a surname two clubs share: both, flagged
    assert "Reece James (James), Chelsea (exact, name shared)" in note
    assert "Daniel James (James), Leeds (exact, name shared)" in note
    assert "unless the conversation settles which one, ask the user" in note
    assert "ask the user" not in names_note("Is Reece James back?", league)
    assert "Daniel" not in names_note("Is Reece James back?", league)  # full name: one
    assert "club Chelsea (close to 'chelsae')" in names_note("chelsae team news", league)
    assert "Aaronson (Aaronson), Leeds (close to 'aaronsen')" in names_note("aaronsen?", league)
    assert names_note("Who is injured?", league).endswith("no player or club.]")
    assert names_note("any news on the striker", league).endswith("no player or club.]")


def test_the_agent_sees_the_names_note(league):
    chat = ScriptedChat(["Which club?"])
    budget = Budget(Limits())
    budget.start_question()
    run_agent(league, "Who is injured?", [], chat, budget)
    question = chat.calls[0]["messages"][-1]["content"]
    assert question == (
        "Who is injured?\n\n[Names found by code in this message: no player or club.]\n"
        "[Reply in the language of the message above.]"
    )


def test_a_detected_language_is_named_in_the_note(league):
    from fpl_agent.agent.language import name_words, reply_language

    names = name_words(league)
    assert reply_language("¿Juega Caicedo el próximo partido?", names) == "Spanish"
    assert reply_language("¿Cuándo vuelve Caicedo?", names) == "Spanish"
    # English, or too short to tell: no named language (the generic note stays)
    for q in ("Will Caicedo play against Leeds?", "Aaronson news", "and Delap?", "Chelsea"):
        assert reply_language(q, names) is None
    chat = ScriptedChat(["No está claro."])
    budget = Budget(Limits())
    budget.start_question()
    run_agent(league, "noticias de lesiones del Chelsea", [], chat, budget)
    assert chat.calls[0]["messages"][-1]["content"].endswith(
        "[Reply in Spanish, the language of the message above.]"
    )


def test_retrieve_without_query_is_an_error(league):
    """The schema requires it but Ollama doesn't enforce that: the model gets an error back."""
    for args in ({"player": "Aaronson"}, {"club": "Chelsea"}, {"query": " "}, {}):
        with pytest.raises(ToolError, match="retrieve needs a 'query'"):
            league.retrieve(**args)


def test_query_naming_no_player_gets_the_clubs_fpl_unavailable_list(world):
    """Not everyone the excerpts name (a match report names 20, and a manager isn't a
    player): FPL's list of the club's players not fully available."""
    session, team, emb = world
    _source(session, "https://club.test/c", "Xabi Alonso said Delap trained.", "Alonso presser")
    index_club(session, "CHE", emb)
    toolbox = new_toolbox(session, [team], emb)
    text, summary = toolbox.retrieve("injuries", club="Chelsea")
    assert "FPL's Chelsea players not fully available" in text
    assert "Caicedo: FPL doubtful" in text  # on FPL's list, though no excerpt names him
    assert "Delap:" not in text and "Alonso:" not in text
    assert summary.endswith("· 1 FPL notes")


def test_the_asked_players_fpl_note_comes_back_without_excerpts(world):
    session, team, emb = world
    toolbox = new_toolbox(session, [team], emb)
    text, _ = toolbox.retrieve("fit", player="Delap")  # no article names Delap
    assert "No excerpts found." in text
    assert "Delap: no FPL note" in text
    assert "Caicedo" not in text  # a named player: no club list


def test_fpl_notes_have_their_own_cap():
    from fpl_agent.agent.tools import Evidence
    from fpl_agent.db.models import Chunk, Source
    from fpl_agent.kb.retrieve import Hit

    def hit(i):
        return Hit(
            chunk=Chunk(id=i, source_id=0, club="CHE", ord=0, start=0, end=1, text="x"),
            source=Source(club="CHE", kind="NEWS", url=f"u{i}"),
            score=0.0,
        )

    ev = Evidence(max_chunks=2, max_notes=2)
    ev.add([hit(-1), hit(-2), hit(-3)])  # a third note is dropped
    kept = ev.add([hit(1), hit(2)])  # excerpts still fit
    assert [n for n, _, new in kept if new] == [3, 4] and ev.dropped == 1


def test_excerpts_are_tagged_with_the_match_they_came_before():
    from datetime import UTC, datetime

    from fpl_agent.agent.tools import _when

    def at(d, h=12):
        return datetime(2026, 11, d, h, 0, tzinfo=UTC)

    schedule = [(at(22, 15), "Newcastle v Arsenal"), (at(29, 16), "Arsenal v Man City")]
    last = at(29, 16)
    assert _when(at(20), last, schedule) == (
        "2026-11-20 12:00 UTC, before Newcastle v Arsenal on 2026-11-22, an earlier match"
    )
    assert _when(at(27), last, schedule) == "2026-11-27 12:00 UTC, before the last match"
    assert _when(at(30), last, schedule) == "2026-11-30 12:00 UTC, after the last match"
    assert _when(datetime(2026, 11, 22, 23, 59, 59, tzinfo=UTC), last, schedule) == (
        "2026-11-22, time not given, the day of Newcastle v Arsenal, an earlier match: "
        "before or after it is unknown"
    )


def test_date_only_source_on_match_day_is_neither_before_nor_after():
    from datetime import UTC, datetime

    from fpl_agent.agent.tools import _when

    kickoff = datetime(2026, 11, 27, 20, 0, tzinfo=UTC)
    date_only = datetime(2026, 11, 27, 23, 59, 59, tzinfo=UTC)  # stored for "2026-11-27"
    assert _when(date_only, kickoff) == (
        "2026-11-27, time not given, the day of the last match: before or after it is unknown"
    )
    assert _when(date_only.replace(day=28), kickoff) == (
        "2026-11-28, time not given, after the last match"
    )
    assert _when(datetime(2026, 11, 27, 21, 0, tzinfo=UTC), kickoff) == (
        "2026-11-27 21:00 UTC, after the last match"
    )


def test_a_first_name_alone_lists_the_players_it_starts(league):
    """ "and Bruno?" offered only the player whose web_name is Bruno, not Bruno Fernandes."""
    from fpl_agent.agent.resolve import names_note

    assert "Liam Delap (Delap), Chelsea (partial 'liam')" in names_note("and liam?", league)
    note = names_note("brenden or moises?", league)
    assert "Aaronson" in note and "Caicedo" in note


def test_an_excerpt_naming_other_clubs_players_is_tagged(league):
    """A match preview lists the opponent's injuries: they're not this club's (eval B1)."""
    session = league.session
    src = _source(
        session,
        "https://leeds.test/preview",
        "Preview: the visitors are without Caicedo, who has a knock.",
        "Leeds v Chelsea preview",
    )
    src.club = "LEE"
    session.add(src)
    session.commit()
    index_club(session, "LEE", league.embedder)
    text, _ = league.retrieve("injury news", club="Leeds")
    assert "Also names other clubs' players: Caicedo (Chelsea): their news is not Leeds's." in text
    assert text.count("Also names") == 1  # the Leeds-only excerpt isn't tagged
    # A surname two clubs share ("James") never tags an excerpt.
    assert league._other_clubs("James was rested.", league.teams[1]) == ""


def test_a_players_excerpts_since_the_last_match_come_first(world):
    """With k=1 the best-matching excerpt is the older one; the newer post-match one wins."""
    session, team, emb = world
    _source(session, "https://c/old", "Delap injury: Delap hamstring injury, out.", "Old", 72)
    _source(session, "https://c/new", "Delap trained today.", "New", 2)
    index_club(session, "CHE", emb)
    plain = new_toolbox(session, [team], emb, k=1)
    assert "Old (published" in plain.retrieve("Delap hamstring injury", player="Delap")[0]
    matches = {team.id: (utcnow() - timedelta(hours=24), "Last match: ...")}
    toolbox = new_toolbox(session, [team], emb, k=1, matches=matches)
    text, _ = toolbox.retrieve("Delap hamstring injury", player="Delap")
    assert "New (published" in text and "Old (published" not in text
    # Fewer recent excerpts than k: the rest come from the full search.
    toolbox = new_toolbox(session, [team], emb, k=2, matches=matches)
    text, _ = toolbox.retrieve("Delap hamstring injury", player="Delap")
    assert text.index("[1] New") < text.index("[2] Old")


def test_the_ingest_tool_runs_once_after_a_press_conference_day(league):
    from fpl_agent.agent.loop import _tools
    from fpl_agent.ingest import IngestReport, record_run

    assert "ingest" not in [t.name for t in _tools(league)]  # no refresher: not offered
    calls = []
    league.refresher = lambda team: calls.append(team.short_name) or IngestReport(new=3)
    assert "ingest" in [t.name for t in _tools(league)]
    kickoff = utcnow() - timedelta(days=1)  # its press-conference day ended at least a day ago
    league.schedules = {11: [(kickoff, "Leeds v Chelsea")]}
    text, _ = league.retrieve("Aaronson fitness")
    assert "has ended since, so newer news may exist: call ingest for Leeds" in text
    out, summary = league.ingest("Leeds")
    assert calls == ["LEE"] and summary == "LEE · 3 new" and "retrieve again" in out
    with pytest.raises(ToolError, match="one ingest per question"):
        league.ingest("Leeds")
    league.ingested = False  # a new question; this time the club was just fetched
    lee = league.find_team("Leeds")
    record_run(league.session, lee, kickoff, utcnow(), IngestReport())
    assert "no press-conference day since" in league.retrieve("Aaronson fitness")[0]
    with pytest.raises(ToolError, match="news is current"):
        league.ingest("Leeds")
    assert calls == ["LEE"]


def test_ingest_time_is_taken_off_the_question_clock():
    t = [0.0]
    budget = Budget(Limits(question_seconds=90), clock=lambda: t[0])
    budget.start_question()
    t[0] = 100.0
    budget.exclude(60.0)  # 60 s of it was fetching news
    assert budget.elapsed == 40.0
    budget.check_time()
