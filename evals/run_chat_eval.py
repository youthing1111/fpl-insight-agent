"""Run the chat evaluation set (`evals/chat_questions.json`) through the agent exactly as
`fpl chat` runs it, and save every reply with its tool steps and evidence for grading by
hand (docs/evaluation.md).

    uv run python evals/run_chat_eval.py [--only A1,D1]

Output goes to `data/evals/<date>/` (git-ignored: it holds scraped text). Each sequence is a
fresh chat; its questions share one history, as in `fpl chat`.
"""

import argparse
import json
import time
from datetime import date
from pathlib import Path

from sqlmodel import select

from fpl_agent.agent.limits import LimitReached
from fpl_agent.agent.loop import Turn, new_toolbox, run_agent
from fpl_agent.cli import (
    _budget,
    _chat,
    _client,
    _embedder,
    _ready_index,
    _ready_roster,
    _reranker,
    _session,
)
from fpl_agent.config import get_settings
from fpl_agent.db.models import Team, utcnow
from fpl_agent.fixtures import fetch_fixtures, match_context, schedule
from fpl_agent.llm import agent_model

HERE = Path(__file__).parent


def _evidence(ans) -> list[dict]:
    return [
        {
            "n": i,
            "title": h.source.title,
            "url": h.source.url,
            "published": str(h.source.published_at),
            "cited": i in ans.cited,
            "text": h.chunk.text,
        }
        for i, h in enumerate(ans.hits, start=1)
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated sequence ids")
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    sequences = json.loads((HERE / "chat_questions.json").read_text())["sequences"]
    sequences = [s for s in sequences if not only or s["id"] in only]

    settings = get_settings()
    out_dir = settings.data_dir / "evals" / date.today().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    with _session(settings) as session, _client(settings) as client:
        _ready_roster(session, client, settings)
        teams = list(session.exec(select(Team).order_by(Team.name)).all())
        _ready_index(session, settings, teams)
        llm = _chat(settings)
        model = agent_model(llm)
        fixtures, now = fetch_fixtures(client, settings.fpl_api_base), utcnow()
        names = {t.id: t.name for t in teams}
        matches = {t.id: match_context(fixtures, t.id, now, names) for t in teams}
        schedules = {t.id: schedule(fixtures, t.id, names) for t in teams}
        for seq in sequences:
            history: list[Turn] = []
            budget = _budget(settings)  # a fresh chat per sequence
            for q in seq["questions"]:
                steps: list[str] = []
                row = {"id": seq["id"], "area": seq["area"], "question": q}
                budget.start_question()
                toolbox = new_toolbox(
                    session,
                    teams,
                    _embedder(settings),
                    _reranker(settings),
                    settings.rerank_pool,
                    k=settings.retrieve_k,
                    matches=matches,
                    schedules=schedules,
                )
                start = time.monotonic()
                try:
                    ans = run_agent(
                        toolbox,
                        q,
                        history,
                        model,
                        budget,
                        on_step=steps.append,
                        on_event=lambda _k, _t, b=budget: b.check_time(),
                        server=llm.server,
                    )
                    history.append(Turn(ans.question, ans.text, ans.trace))
                    row |= {
                        "reply": ans.text,
                        "direct": ans.direct,
                        "verified_quotes": len(ans.verified),
                        "evidence": _evidence(ans),
                    }
                except LimitReached as exc:
                    row["error"] = f"limit: {exc}"
                row |= {"steps": steps, "seconds": round(time.monotonic() - start, 1)}
                results.append(row)
                print(f"{seq['id']} {row['seconds']:>5}s  {q}")
                for s in steps:
                    print(f"    {s}")
                print("    " + (row.get("reply") or row.get("error", "")).replace("\n", "\n    "))
                print()

    (out_dir / "chat.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print(f"saved {out_dir / 'chat.json'}")


if __name__ == "__main__":
    main()
