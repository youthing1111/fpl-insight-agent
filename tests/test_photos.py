"""M6 POC: training-photo captions from page HTML (synthetic pages)."""

from fpl_agent.ingest import with_photo_captions
from fpl_agent.sources.photos import is_training_gallery, photo_captions

PAGE = """
<meta property="og:image" content="https://assets.test/prod/images/xl/966fcd0d849a-london-england-dec-4-sam-taylor-during-a-training-session-at-the-centre.webp">
<figure><img src="https://img.test/a.jpg"><figcaption>
  1 BIT CHILLY? : Alex Smith and Ben Jones on the way to training.</figcaption></figure>
<figcaption>BIT CHILLY? : Alex Smith and Ben Jones on the way to training.</figcaption>
<img src="https://assets.test/prod/images/m/aaaa1111bbbb-london-england-dec-1-ola-berg-during-a-training-session-at-the-centre.webp">
<img src="https://assets.test/AM011011.jpg">
<img src="https://assets.test/123abc456def-london-england-sam-taylor-scores-a-goal-during-the-match.webp">
"""


def test_training_galleries_are_recognised():
    assert is_training_gallery("Gallery: Ready for Fulham!")
    assert is_training_gallery("The best training snaps ahead of City showdown")
    assert is_training_gallery("Gallery: Hard at work", "https://club.test/training-gallery-x")
    assert not is_training_gallery("Gallery: 35 photos from our City showdown")  # a match
    assert not is_training_gallery("Training ground update")  # not a gallery


def test_captions_come_from_figcaptions_and_agency_file_names():
    assert photo_captions(PAGE) == [
        "BIT CHILLY? : Alex Smith and Ben Jones on the way to training.",
        "london england dec 4 sam taylor during a training session at the centre",
    ]  # deduplicated (counter stripped); another article's photo and ids are left out


def test_captions_already_in_the_text_are_not_repeated():
    text = "Intro. BIT CHILLY? : Alex Smith and Ben Jones on the way to training."
    out = with_photo_captions(text, PAGE)
    assert out.count("Alex Smith") == 1
    assert out.endswith(
        "Photo: london england dec 4 sam taylor during a training session at the centre"
    )
    assert with_photo_captions(None, "<p>no photos</p>") is None


def test_shop_images_are_not_captions():
    shop = (
        '<meta property="og:image" content="https://img.test/Merchandise Shop - App Assets/x.jpg">'
        '<img src="https://img.test/Merchandise Shop - App Assets/chelsea-nike-strike-training-'
        'drill-top-pitch-blue.jpg"><img src="https://img.test/news/2026/abc-sam-taylor-nike-'
        'training-top-kids-blue-edition.jpg">'
    )
    assert photo_captions(shop) == []
    product = '<meta property="og:image" content="https://img.test/n/abc-sam-taylor-nike-training-top-kids-blue.jpg">'
    assert photo_captions(product) == []


def test_stored_captions_are_recomputed(tmp_path, session):
    from datetime import timedelta

    from sqlmodel import select

    from fpl_agent.db.models import Source, SourceKind, Team, utcnow
    from fpl_agent.ingest import enrich_galleries

    session.add(Team(id=6, code=8, short_name="CHE", name="Chelsea"))
    session.commit()
    page = tmp_path / "g.html"
    page.write_text(PAGE)
    session.add(
        Source(
            club="CHE",
            kind=SourceKind.NEWS,
            url="https://club.test/training-gallery-x",
            title="Training gallery: Hard at work",
            text="Intro.\n\nPhoto: Club Nike Training Top Blue",
            raw_path=str(page),
            published_at=utcnow() - timedelta(hours=1),
        )
    )
    session.commit()
    assert enrich_galleries(session, session.get(Team, 6)) == 1
    src = session.exec(select(Source)).one()
    assert src.kind is SourceKind.TRAINING_GALLERY and "Nike" not in src.text
    assert src.text.startswith("Intro.\n\nPhoto: BIT CHILLY?")
    assert enrich_galleries(session, session.get(Team, 6)) == 0  # unchanged: not rewritten
