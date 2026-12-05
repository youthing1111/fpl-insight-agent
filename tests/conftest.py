import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from fpl_agent.db import models  # noqa: F401
from fpl_agent.db.session import CONNECT_ARGS, prepare_engine
from fpl_agent.http import PoliteClient

UA = "fpl-test/0.1"


@pytest.fixture
def polite():
    with PoliteClient(UA, min_interval_s=0, sleep=lambda _s: None) as client:
        yield client


@pytest.fixture
def session():
    # One shared in-memory DB for every thread: the agent's tools run on worker threads.
    engine = prepare_engine(
        create_engine("sqlite://", connect_args=CONNECT_ARGS, poolclass=StaticPool)
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def article_html(title: str, paragraphs: list[str]) -> str:
    """Synthetic club article page with nav boilerplate around the real content."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        f"<html><head><title>{title}</title></head><body>"
        "<nav><a href='/'>Home</a><a href='/news'>News</a><a href='/shop'>Shop</a></nav>"
        f"<main><article><h1>{title}</h1>{body}</article></main>"
        "<footer>Copyright Example FC</footer></body></html>"
    )


PRESSER_PARAGRAPHS = [
    "The head coach gave an update on the squad ahead of Saturday's match at home.",
    "Our captain picked up a hamstring problem in training and will be assessed "
    "over the next 48 hours before a final decision is made on his involvement.",
    "The young winger is back in full training after illness and is available for "
    "selection, while the goalkeeper remains out with a long-term knee injury.",
]
