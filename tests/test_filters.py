import pytest

from fpl_agent.db.models import Player, Team
from fpl_agent.filters import exclusion_reason, men_names, page_tags

PLAYERS = [
    dict(id=1, web_name="James", first_name="Reece", second_name="James"),
    dict(id=2, web_name="Estêvão", first_name="Estêvão", second_name="Almeida"),
    dict(id=3, web_name="Old", first_name="Gone", second_name="Player", active=False),
]


@pytest.fixture
def men(session):
    team = Team(id=6, code=8, short_name="CHE", name="Chelsea")
    session.add(team)
    session.commit()
    session.add_all(Player(team_id=6, **p) for p in PLAYERS)
    session.commit()
    return men_names(session, team)


def reason(men, *, title="Club news", text="", tags=(), feed_tags=()):
    return exclusion_reason(
        title=title,
        text=text,
        tags=list(tags),
        club_name="Chelsea",
        men=men,
        feed_tags=list(feed_tags),
    )


def test_page_tags_reads_club_editorial_tags():
    html = "<script>googletag.pubads().setTargeting('tags', 'Men, Premier League,');</script>"
    assert page_tags(html) == ["Men", "Premier League"]
    assert page_tags("<html></html>") == []


@pytest.mark.parametrize(
    ("kwargs", "excluded"),
    [
        ({"tags": ["Women", "Liverpool Women"]}, True),
        ({"title": "Confirmed Chelsea Women line up"}, True),
        ({"tags": ["Coach Name"], "text": "Victory in the Women's Super League."}, True),
        # surname collision: Lauren James is not Reece James
        ({"tags": ["Women"], "text": "Lauren James returns to training."}, True),
        # untagged men's team news must never be dropped
        ({"tags": ["Head Coach"], "text": "The squad trained before the trip."}, False),
        # a men's signal wins on mixed pages
        ({"tags": ["Men", "Women"], "text": "A week of fixtures for every team."}, False),
        ({"tags": ["Women"], "text": "Reece James and the WSL stars took part."}, False),
        ({"text": "Estevao and the Chelsea Women captain shared the award."}, False),  # accents
        ({"tags": ["Women"], "text": "Gone Player watched on."}, True),  # inactive player
        # promotional feed tags beat everything, even a named first-team player
        ({"feed_tags": ["franchise:Giveaways"], "text": "Win boots signed by Reece James"}, True),
        ({"feed_tags": ["label:Gaming"], "tags": ["Men"]}, True),
        ({"feed_tags": ["franchise:injury-news"], "text": "Reece James is out."}, False),
        # youth: tag/title beat player names (FPL lists academy players too)
        ({"tags": ["U18 - FA Youth Cup"], "title": "FA Youth Cup ticket news"}, True),
        ({"tags": ["Under-18s"], "text": "Reece James watched the Under-18s."}, True),
        ({"title": "Midfielder named in squad for Under-17 World Cup"}, True),
        ({"text": "Tickets for the FA Youth Cup tie go on sale."}, True),
        # ...but first-team tags beat youth tags, and names beat youth text
        ({"tags": ["Men", "Under-18s"], "title": "Club diary"}, False),
        ({"tags": ["Premier League", "Academy"], "title": "Debut for academy graduate"}, False),
        ({"text": "Reece James came through the FA Youth Cup side."}, False),
    ],
)
def test_exclusion_reason(men, kwargs, excluded):
    assert (reason(men, **kwargs) is not None) is excluded


def test_players_who_left_are_not_a_mens_signal(session):
    from fpl_agent.db.models import FplStatus, StatusLabel, utcnow

    team = Team(id=6, code=8, short_name="CHE", name="Chelsea")
    session.add(team)
    session.commit()
    session.add_all(
        [
            Player(id=1, team_id=6, web_name="Stays", first_name="Ann", second_name="Stays"),
            Player(id=2, team_id=6, web_name="Loaned", first_name="Bob", second_name="Loaned"),
        ]
    )
    session.commit()
    session.add_all(
        [
            FplStatus(player_id=1, status="d", label=StatusLabel.DOUBTFUL),
            # player 2 was available, then left on loan: the old row is closed
            FplStatus(player_id=2, status="a", label=StatusLabel.AVAILABLE, expires_at=utcnow()),
            FplStatus(player_id=2, status="u", label=StatusLabel.OUT, news="Joined X on loan"),
        ]
    )
    session.commit()
    men = men_names(session, team)
    assert men.search("ann stays") and not men.search("bob loaned")
    kept = exclusion_reason(
        title="x",
        text="Bob Loaned scored for X Women.",
        tags=["Women"],
        club_name="Chelsea",
        men=men,
    )
    assert kept is not None  # a departed player's name no longer rescues the page
