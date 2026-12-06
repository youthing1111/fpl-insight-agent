"""Retrieval eval: precision and recall of the excerpts against hand-labelled articles
(`evals/retrieval_labels.json`), for the agent's `retrieve` path and the plain KB search,
plus ablations of the search (no recency, no reranker, keyword or vector only).

    uv run python evals/run_retrieval_eval.py [--only P1,C2] [--k 6]

Relevance is per article (source URL), judged by hand on the local database of the date in
the labels file. Articles ingested after that date are unlabelled, so they count as not
relevant: re-label (or read the per-query output) after a big ingest.

Metrics, at k excerpts per query:
- precision: share of returned excerpts whose article is relevant (queries with no
  relevant article count every excerpt as not relevant: that is what the agent then reads)
- recall: relevant articles found / min(relevant articles, k), over queries that have any
- MRR: 1 / rank of the first relevant excerpt (0 when none)
- articles: distinct articles among the k excerpts (k = no repeats)

Output: a table on stdout and per-query results in `data/evals/<date>/retrieval.json`
(git-ignored).
"""

import argparse
import json
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from sqlmodel import col, select

from fpl_agent.agent.loop import new_toolbox
from fpl_agent.cli import _client, _embedder, _reranker, _session
from fpl_agent.config import get_settings
from fpl_agent.db.models import Chunk, Source, Team, utcnow
from fpl_agent.fixtures import fetch_fixtures, match_context, schedule
from fpl_agent.kb import retrieve as kb
from fpl_agent.llm import QUERY_INSTRUCTION

HERE = Path(__file__).parent


@contextmanager
def _recency(weight: float):
    saved = kb.RECENCY_WEIGHT
    kb.RECENCY_WEIGHT = weight
    try:
        yield
    finally:
        kb.RECENCY_WEIGHT = saved


def _urls(session, chunk_ids: list[int]) -> list[str]:
    """Source URL per chunk id, in order."""
    if not chunk_ids:
        return []
    chunks = {c.id: c for c in session.exec(select(Chunk).where(col(Chunk.id).in_(chunk_ids)))}
    srcs = {
        s.id: s.url
        for s in session.exec(
            select(Source).where(col(Source.id).in_({c.source_id for c in chunks.values()}))
        )
    }
    return [srcs[chunks[i].source_id] for i in chunk_ids]


def score(returned: list[str], relevant: set[str], k: int) -> dict:
    top = returned[:k]
    hits = [u in relevant for u in top]
    found = len(set(top) & relevant)
    first = next((i for i, h in enumerate(hits, 1) if h), None)
    return {
        "precision": sum(hits) / len(top) if top else None,
        "recall": found / min(len(relevant), k) if relevant else None,
        "mrr": 1 / first if first else 0.0,
        "articles": len(set(top)),
        "returned": len(top),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated query ids")
    ap.add_argument("--k", type=int, default=None, help="excerpts per query (default config)")
    args = ap.parse_args()
    settings = get_settings()
    k = args.k or settings.retrieve_k
    labels = json.loads((HERE / "retrieval_labels.json").read_text())
    queries = [q for q in labels["queries"] if not args.only or q["id"] in args.only.split(",")]
    embedder, reranker = _embedder(settings), _reranker(settings)

    with _session(settings) as session, _client(settings) as client:
        teams = list(session.exec(select(Team)).all())
        by_short = {t.short_name: t for t in teams}
        fixtures, now = fetch_fixtures(client, settings.fpl_api_base), utcnow()
        names = {t.id: t.name for t in teams}
        matches = {t.id: match_context(fixtures, t.id, now, names) for t in teams}
        schedules = {t.id: schedule(fixtures, t.id, names) for t in teams}

        def tool(q):
            box = new_toolbox(
                session, teams, embedder, reranker, settings.rerank_pool, k, matches, schedules
            )
            box.retrieve(query=q["query"], player=q.get("player"), club=q["club"])
            return [i for i in box.evidence.hits if i > 0]

        def search(q, rerank=True, weight=kb.RECENCY_WEIGHT):
            with _recency(weight):
                hits = kb.search(
                    session,
                    q["club"],
                    q["query"],
                    embedder,
                    k=k,
                    reranker=reranker if rerank else None,
                    rerank_pool=settings.rerank_pool,
                )
            return [h.chunk.id for h in hits]

        def bm25(q):
            fq = kb.fts_query(q["query"])
            return kb._bm25(session, q["club"], fq, k, None) if fq else []

        def vec(q):
            v = embedder.embed([QUERY_INSTRUCTION + q["query"]])[0]
            return kb._vec(session, q["club"], v, k, None)

        variants = {
            "tool (agent's retrieve)": tool,
            "search": search,
            "search, no recency": lambda q: search(q, weight=0.0),
            "search, no reranker": lambda q: search(q, rerank=False),
            "search, no reranker or recency": lambda q: search(q, rerank=False, weight=0.0),
            "keyword (BM25) only": bm25,
            "vector only": vec,
        }
        results: dict[str, dict[str, dict]] = {name: {} for name in variants}
        for q in queries:
            assert q["club"] in by_short, q
            relevant = set(q["relevant"])
            for name, run in variants.items():
                urls = _urls(session, run(q))
                results[name][q["id"]] = score(urls, relevant, k) | {"urls": urls[:k]}

    def mean(rows, key):
        vals = [r[key] for r in rows if r[key] is not None]
        return sum(vals) / len(vals) if vals else float("nan")

    n_rel = sum(bool(q["relevant"]) for q in queries)
    print(
        f"{len(queries)} queries ({n_rel} with relevant articles), k={k}, "
        f"labels {labels['labelled']}\n"
    )
    print(f"{'variant':34} {'precision':>9} {'recall':>7} {'MRR':>6} {'articles':>8}")
    for name, per_q in results.items():
        rows = list(per_q.values())
        print(
            f"{name:34} {mean(rows, 'precision'):9.2f} {mean(rows, 'recall'):7.2f} "
            f"{mean(rows, 'mrr'):6.2f} {mean(rows, 'articles'):8.1f}"
        )
    main_variant = results["tool (agent's retrieve)"]
    print("\nper query (agent's retrieve): precision / recall / articles")
    for q in queries:
        r = main_variant[q["id"]]
        rec = "  -  " if r["recall"] is None else f"{r['recall']:.2f}"
        prec = "  -  " if r["precision"] is None else f"{r['precision']:.2f}"
        print(f"  {q['id']:4} {q['club']} {q['query'][:34]:34} {prec} / {rec} / {r['articles']}")

    out = Path(settings.data_dir) / "evals" / date.today().isoformat()
    out.mkdir(parents=True, exist_ok=True)
    (out / "retrieval.json").write_text(json.dumps(results, indent=1))
    print(f"\nper-query results: {out / 'retrieval.json'}")


if __name__ == "__main__":
    main()
