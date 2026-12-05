from datetime import timedelta

from kb_fakes import FakeChat, FakeEmbedder, FakeReranker
from sqlmodel import select

from fpl_agent.db.models import (
    Chunk,
    FplStatus,
    Player,
    Source,
    SourceKind,
    StatusLabel,
    Team,
    utcnow,
)
from fpl_agent.ingest import _drop, content_hash
from fpl_agent.kb.answer import answer_question, quote_in_source
from fpl_agent.kb.chunk import chunk_text
from fpl_agent.kb.entities import mentioned, player_patterns
from fpl_agent.kb.retrieve import candidate_ids, fts_query, search
from fpl_agent.kb.store import index_club

INJURY = (
    "The head coach gave an update after the defeat on Saturday.\n"
    "Asked about the midfielder, he said: 'It's a knock and we need to wait until tomorrow "
    "to see how he is.'\n"
    "The striker remains out with a hamstring problem and will miss the next match."
)
PREVIEW = "Ahead of the game, the coach confirmed that the midfielder is ready to start."


def new_team() -> Team:
    return Team(id=6, code=8, short_name="CHE", name="Chelsea")


def _setup(session):
    session.add(new_team())
    session.commit()
    session.add(
        Player(
            id=1, team_id=6, web_name="Caicedo", first_name="Moisés", second_name="Caicedo Corozo"
        )
    )
    session.add(Player(id=2, team_id=6, web_name="Delap", first_name="Liam", second_name="Delap"))
    session.commit()
    session.add(FplStatus(player_id=1, status="d", label=StatusLabel.DOUBTFUL, news="Knock"))
    session.commit()


def _source(session, url, text, title, hours_ago=1, dup_of=None) -> Source:
    s = Source(
        club="CHE",
        kind=SourceKind.NEWS,
        url=url,
        title=title,
        text=text,
        published_at=utcnow() - timedelta(hours=hours_ago),
        content_hash=content_hash(text),
        duplicate_of_id=dup_of,
    )
    session.add(s)
    session.commit()
    return s


# --- chunking -----------------------------------------------------------------------------


def test_chunks_are_verbatim_slices_within_size():
    text = "\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(12))
    spans = chunk_text(text, max_chars=600, overlap_chars=400)
    assert len(spans) > 1
    assert spans[0].start == 0 and spans[-1].end == len(text)
    for s in spans:
        piece = text[s.start : s.end]
        assert piece.strip() and len(piece) <= 600 + 400
    starts = [s.start for s in spans]
    assert starts == sorted(starts)


def test_long_paragraph_is_cut_at_sentences():
    text = " ".join(f"Sentence number {i} is here." for i in range(100))
    spans = chunk_text(text, max_chars=300)
    assert len(spans) > 3
    assert all(text[s.start : s.end].rstrip().endswith(".") for s in spans)


# --- quote check / entities --------------------------------------------------------------


def test_quote_check_is_verbatim_but_tolerates_quote_marks_and_spaces():
    lq, rq = chr(0x2018), chr(0x2019)  # curly quotes as club sites publish them
    src = f"He said: {lq}It{rq}s a knock and we need to wait{rq} after the game."
    assert quote_in_source("It's a knock and we  need to wait", src)
    assert not quote_in_source("It's a serious knock", src)
    assert not quote_in_source("a knock", src)  # too short to count as a quote


def test_player_patterns_fold_accents_and_skip_shared_surnames():
    players = [
        Player(id=1, team_id=6, web_name="Caicedo", first_name="Moisés", second_name="Caicedo"),
        Player(id=2, team_id=6, web_name="R.James", first_name="Reece", second_name="James"),
        Player(id=3, team_id=6, web_name="Lewis", first_name="Josh", second_name="James"),
    ]
    pats = player_patterns(players)
    assert mentioned("Is Moises fit? Caicedo trained", pats) == [1]
    assert mentioned("Reece James is back", pats) == [2]
    assert 3 not in mentioned("James played", pats)  # "James" alone is ambiguous


def test_fts_query_drops_stopwords_and_syntax():
    assert fts_query('Is "Caicedo" fit for the match?') == '"caicedo" OR "fit" OR "match"'
    assert fts_query("is the") is None


# --- index ---------------------------------------------------------------------------------


def test_index_is_incremental_and_follows_dedup_and_drops(session, tmp_path):
    _setup(session)
    a = _source(session, "https://club.test/a", INJURY, "Coach on the midfielder's knock")
    b = _source(session, "https://club.test/b", PREVIEW, "Match preview", hours_ago=12)
    emb = FakeEmbedder()
    r = index_club(session, "CHE", emb)
    assert (r.indexed, r.sources) == (2, 2) and r.chunks >= 2
    chunk = session.exec(select(Chunk).where(Chunk.source_id == a.id)).first()
    assert a.text[chunk.start : chunk.end] == chunk.text

    assert index_club(session, "CHE", emb).indexed == 0  # nothing new: no embedding calls

    b.duplicate_of_id = a.id  # dedup now says b is a copy
    session.commit()
    r = index_club(session, "CHE", emb)
    assert r.removed == 1
    assert not session.exec(select(Chunk).where(Chunk.source_id == b.id)).all()

    _drop(session, a, None)  # excluded at ingest: chunks go with the row
    assert not session.exec(select(Chunk)).all()
    assert session.exec(select(Source).where(Source.id == a.id)).first() is None


def test_search_hybrid_and_candidate_restriction(session):
    _setup(session)
    a = _source(session, "https://club.test/a", INJURY, "Coach on the midfielder's knock")
    _source(session, "https://club.test/b", PREVIEW, "Match preview", hours_ago=12)
    emb = FakeEmbedder()
    index_club(session, "CHE", emb)
    hits = search(session, "CHE", "hamstring striker", emb, k=2)
    assert hits[0].source.id == a.id and hits[0].bm25_rank == 1
    old = candidate_ids(session, "CHE", since=utcnow() - timedelta(hours=6))
    hits = search(session, "CHE", "ready to start", emb, k=5, ids=old)
    assert {h.source.id for h in hits} == {a.id}  # the preview is outside the window
    assert search(session, "CHE", "anything", emb, ids=[]) == []


def test_reranker_reorders_the_fused_pool(session):
    _setup(session)
    a = _source(session, "https://club.test/a", INJURY, "Coach on the midfielder's knock")
    b = _source(session, "https://club.test/b", PREVIEW, "Match preview", hours_ago=12)
    emb = FakeEmbedder()
    index_club(session, "CHE", emb)
    question = "hamstring striker ready to start"
    assert search(session, "CHE", question, emb, k=1)[0].source.id == a.id  # BM25 favours a

    rr = FakeReranker(["ready to start", "coach confirmed", "ahead of the game"])
    hits = search(session, "CHE", question, emb, k=1, reranker=rr, rerank_pool=5)
    assert [h.source.id for h in hits] == [b.id]
    assert hits[0].rerank_score == 3.0
    assert len(rr.seen) == 2  # both candidates scored, cut to k after
    assert rr.seen[0].startswith(("Coach on", "Match preview"))  # title gives context


# --- answers -------------------------------------------------------------------------------


def _ask(session, reply):
    emb, chat = FakeEmbedder(), FakeChat(reply)
    index_club(session, "CHE", emb)
    team = session.get(Team, 6)
    return answer_question(session, team, "Is Caicedo fit?", emb, chat), chat


def test_answer_keeps_verified_quotes_and_attaches_fpl_note(session):
    _setup(session)
    _source(session, "https://club.test/a", INJURY, "Coach on Caicedo")
    ans, chat = _ask(
        session,
        {
            "citations": [
                {"source": 1, "quote": "It's a knock and we need to wait until tomorrow"},
                {"source": 1, "quote": "He will definitely play on Saturday"},
                {"source": 9, "quote": "out of range source number"},
            ],
            "players": [{"player": "Caicedo", "label": "doubtful"}],
            "answer": "Doubtful: a knock, assessed tomorrow [1].",
        },
    )
    assert [c.quote for c in ans.verified] == ["It's a knock and we need to wait until tomorrow"]
    assert len(ans.rejected) == 2
    assert "Caicedo: doubtful" in ans.text and ans.cited == [1]  # shown as written
    assert [p.id for p, _ in ans.fpl_notes] == [1]
    prompt = chat.messages[1]["content"]
    assert "FPL notes (FPL editors" in prompt and "[1] Coach on Caicedo" in prompt


def test_answer_with_only_fabricated_quotes_is_shown_without_quote_marks(session):
    _setup(session)
    _source(session, "https://club.test/a", INJURY, "Coach on Caicedo")
    ans, _ = _ask(
        session,
        {
            "citations": [{"source": 1, "quote": "Caicedo is fully fit and will start"}],
            "players": [{"player": "Caicedo", "label": "available"}],
            "answer": "Caicedo is fit.",
        },
    )
    assert not ans.verified and '"' not in ans.text
    assert ans.text.startswith("Caicedo is fully fit and will start")  # the reply, as written


def test_no_sources_the_model_says_so_itself(session):
    _setup(session)
    chat = FakeChat({"answer": "Nothing in the sources covers Delap."})
    # Delap has no FPL note either (Caicedo's would become the source: the FPL fallback)
    ans = answer_question(session, session.get(Team, 6), "Is Delap fit?", FakeEmbedder(), chat)
    assert ans.text == "Nothing in the sources covers Delap." and chat.messages
    assert not ans.hits and not ans.citations


def test_excerpts_are_tagged_before_or_after_the_last_match(session):
    from fpl_agent.kb.answer import build_messages
    from fpl_agent.kb.retrieve import Hit

    _setup(session)
    post = _source(session, "https://club.test/a", INJURY, "Coach reacts", hours_ago=2)
    pre = _source(session, "https://club.test/b", PREVIEW, "Match preview", hours_ago=30)
    index_club(session, "CHE", FakeEmbedder())
    chunks = {c.source_id: c for c in session.exec(select(Chunk))}
    hits = [Hit(chunks[s.id], s, 1.0) for s in (post, pre)]
    team = session.get(Team, 6)
    kickoff = utcnow() - timedelta(hours=5)
    prompt = build_messages(team, "Is Caicedo fit?", hits, [], utcnow(), kickoff)[1]["content"]
    assert prompt.startswith("Sources:\n\nThe last match kicked off ")
    assert "[1] Coach reacts (published" in prompt and ", after the last match," in prompt
    assert ", before the last match," in prompt
    plain = build_messages(team, "Is Caicedo fit?", hits, [], utcnow())[1]["content"]
    assert "last match" not in plain  # no kickoff known: unchanged prompt


def test_fpl_notes_become_citable_when_the_club_news_has_nothing(session):
    from fpl_agent.kb.answer import answer_from_hits

    _setup(session)  # Caicedo has an FPL note "Knock"; no club sources at all
    reply = {
        "citations": [{"source": 1, "quote": "FPL status doubtful. Knock."}],
        "players": [{"player": "Caicedo", "label": "doubtful"}],
        "answer": "According to FPL, Caicedo is doubtful with a knock [1].",
    }
    chat = FakeChat(reply)
    ans = answer_from_hits(
        session, session.get(Team, 6), "Who is injured?", [], chat, extra_player_ids={1}
    )
    assert [c.verified for c in ans.citations] == [True]
    assert ans.citations[0].source.title == "FPL status note: Caicedo"
    system, user = chat.messages[0]["content"], chat.messages[1]["content"]
    assert "FPL editors' status notes instead" in system
    assert "[1] FPL status note: Caicedo" in user and "FPL notes (FPL editors" not in user

    reply = {"answer": "No source covers Delap."}  # nothing from the club or FPL
    no_notes = answer_from_hits(session, session.get(Team, 6), "Is Delap fit?", [], FakeChat(reply))
    assert no_notes.text == "No source covers Delap." and not no_notes.hits


def test_quote_check_ignores_accents_but_not_words():
    assert quote_in_source("Tomás Okafor went off injured", "Tomas Okafor went off injured.")
    assert not quote_in_source("Tomas Okafor is fully fit", "Tomas Okafor went off injured.")


def test_quotes_are_checked_silently(session):
    from fpl_agent.kb.answer import check_quotes, cited_sources
    from fpl_agent.kb.retrieve import Hit

    _setup(session)
    src = _source(session, "https://club.test/a", INJURY, "Coach on Caicedo")
    index_club(session, "CHE", FakeEmbedder())
    hits = [Hit(session.exec(select(Chunk)).first(), src, 1.0)]
    raw = (
        'Caicedo is doubtful: Alonso said "it\'s a knock and we need to wait" [1]. '
        'He also said "he will definitely play on Saturday", he added [1]. '
        'A "knock" is short. Nothing cites [7].'
    )
    text, cits = check_quotes(raw, hits)
    assert [(c.n, c.verified) for c in cits] == [(1, True), (1, False)]
    assert '"it\'s a knock and we need to wait" [1]' in text  # verified: unchanged, no marks
    assert "said he will definitely play on Saturday, he added [1]" in text  # quote marks gone
    assert '"knock"' in text and "✓" not in text and "✗" not in text
    assert cited_sources(text, hits) == [1]  # [7] isn't a source


def test_a_sentence_copied_without_quote_marks_is_verified_and_marked():
    from types import SimpleNamespace

    from fpl_agent.kb.answer import check_quotes

    hits = [SimpleNamespace(source=SimpleNamespace(text=INJURY))]
    raw = (
        "Update: **The striker remains out with a hamstring problem.** [1] "
        "Alonso: we need to wait until tomorrow to see how he is [1].\n"
        "- The head coach gave an update after the defeat on Saturday. [1]\n"
        "The striker is out [1]. The striker remains out with a calf problem [1]. "
        "The striker remains out with a hamstring problem [2]."
    )
    text, cits = check_quotes(raw, hits)
    assert text.splitlines() == [
        'Update: "The striker remains out with a hamstring problem." [1] '
        'Alonso: "we need to wait until tomorrow to see how he is" [1].',
        '- "The head coach gave an update after the defeat on Saturday." [1]',
        # too short, not word for word, a source that doesn't exist: unchanged
        "The striker is out [1]. The striker remains out with a calf problem [1]. "
        "The striker remains out with a hamstring problem [2].",
    ]
    assert [(c.n, c.verified) for c in cits] == [(1, True)] * 3


def test_quote_stream_matches_check_quotes_however_the_reply_is_split():
    from types import SimpleNamespace

    from fpl_agent.kb.answer import QuoteStream, check_quotes

    hits = [SimpleNamespace(source=SimpleNamespace(text=INJURY))]
    replies = [
        'Alonso said "it\'s a knock and we need to wait" [1]. He said "he will play on '
        'Saturday", he added [1]. A "knock" is short.',
        "Fake “the striker is fully fit again” [1] and real “remains out with "
        "a hamstring problem”.",
        'Unclosed "quote at the end',
        'Empty "" then "will miss the next match" [12] then "it\'s a knock\nsplit".',
        '"will miss the next match"' + "x" * 70 + "[1] and [notref] " + '"see how he is" [',
        "Copied: **The striker remains out with a hamstring problem.** [1] then plain [1]\n"
        'and "it\'s a knock" [1] and "open [1] still" we need to wait until tomorrow [1]',
    ]
    for reply in replies:
        expected = check_quotes(reply, hits)[0]
        for cut in range(len(reply) + 1):  # every two-chunk split
            qs = QuoteStream(lambda: hits)
            assert qs.feed(reply[:cut]) + qs.feed(reply[cut:]) + qs.close() == expected
        qs = QuoteStream(lambda: hits)  # one character at a time, like streamed tokens
        assert "".join(qs.feed(c) for c in reply) + qs.close() == expected


def test_quote_stream_holds_each_sentence_until_its_source_and_passes_direct_replies_through():
    from types import SimpleNamespace

    from fpl_agent.kb.answer import QuoteStream

    hits = [SimpleNamespace(source=SimpleNamespace(text=INJURY))]
    qs = QuoteStream(lambda: hits)
    assert qs.feed("He said ") == ""  # may still be a copied sentence: held until its [n]
    assert qs.feed('"made up words here') == ""
    assert qs.feed('" and more [1') == ""
    assert qs.feed("]. Next") == "He said made up words here and more [1]"
    assert qs.feed(" line\n") == ". Next line\n"  # a line end with no [n] releases it too
    direct = QuoteStream(lambda: None)  # no tool ran: shown as written
    assert direct.feed('"made up words here" ') == '"made up words here" '
