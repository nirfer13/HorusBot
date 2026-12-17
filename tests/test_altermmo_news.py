# -*- coding: utf-8 -*-
"""News of altermmo.pl on its Discord channel (cogs/altermmo_news.py).

No network and no Discord.

Run from the repo root: python -m pytest tests/test_altermmo_news.py
"""

import asyncio
import datetime as dt
import functools
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cogs import altermmo_news as mod  # noqa: E402

NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)


def runs(test):
    """Runs an async test without a pytest plugin (Horus's requirements have none)."""
    @functools.wraps(test)
    def wrapper(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))
    return wrapper


def raw(article_id, title, lead="", *, age_hours=1.0, link=None, image=None):
    published = NOW - dt.timedelta(hours=age_hours)
    media = {"wp:featuredmedia": [{"source_url": image}]} if image else {}
    return {
        "id": article_id,
        "date_gmt": published.strftime("%Y-%m-%dT%H:%M:%S"),
        "link": link or f"https://altermmo.pl/news-{article_id}/",
        "title": {"rendered": title},
        "excerpt": {"rendered": lead},
        "_embedded": media,
    }


XL = raw(31895, "Według MTN w XLGAMES ma zostać około 30 osób", age_hours=8)
XL_AGAIN = raw(32032, "XL Games ma planować redukcję zespołu do około 30 osób", age_hours=4)
SWTOR = raw(31897, "Star Wars: The Old Republic 8.0 już w grze", age_hours=1)


# ---------- fakes ----------

class FakeChannel:
    def __init__(self):
        self.sent = []
        self.cards = []
        self.files = []
        self.send_error = None

    async def send(self, content, embed=None, file=None, allowed_mentions=None):
        if self.send_error:
            raise self.send_error
        assert content.startswith("<") and content.endswith(">"), "no second preview"
        self.sent.append(content.strip("<>"))
        self.cards.append(embed)
        self.files.append(file)


class Site:
    def __init__(self):
        self.rows = []
        self.calls = []
        self.picture = ("image/jpeg", b"jpeg bytes")

    async def get(self, **params):
        self.calls.append(params)
        rows = sorted(self.rows, key=lambda row: row["date_gmt"], reverse=True)
        return rows[: int(params["per_page"])]


    async def download(self, url):
        if isinstance(self.picture, Exception):
            raise self.picture
        return self.picture


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A Horus that has been running for a day: `make()` gives a fresh process."""
    monkeypatch.setattr(mod, "STATE_FILE", str(tmp_path / "altermmo_news.json"))
    site, channel = Site(), FakeChannel()
    bot = SimpleNamespace(get_channel=lambda _id: channel if _id == mod.CHANNEL_ID else None)

    def make(first_run=False):
        cog = mod.AlterMMONews(bot)
        cog._get = site.get
        cog._download = site.download
        cog._now = lambda: NOW
        if not first_run and cog._since is None:
            cog._since = NOW - dt.timedelta(days=1)
            cog._save_state()
        return cog

    return SimpleNamespace(site=site, channel=channel, make=make)


def link(row):
    return row["link"]


# ---------- what is posted ----------

@runs
async def test_a_new_article_is_posted_once(world):
    world.site.rows = [SWTOR]
    cog = world.make()
    assert await cog.check() == 1
    assert await cog.check() == 0
    assert world.channel.sent == [link(SWTOR)]


@runs
async def test_several_are_posted_oldest_first(world):
    # Also two about one thing: nothing is left out here.
    world.site.rows = [SWTOR, XL, XL_AGAIN]
    await world.make().check()
    assert world.channel.sent == [link(XL), link(XL_AGAIN), link(SWTOR)]


@runs
async def test_first_run_posts_nothing_old(world):
    world.site.rows = [SWTOR]
    cog = world.make(first_run=True)
    assert await cog.check() == 0
    world.site.rows.append(raw(40000, "Nowa gra", age_hours=-0.01))
    assert await cog.check() == 1
    assert world.channel.sent == ["https://altermmo.pl/news-40000/"]


@runs
async def test_after_a_restart_nothing_is_repeated_even_if_the_message_was_deleted(world):
    world.site.rows = [SWTOR]
    await world.make().check()
    assert await world.make().check() == 0


@runs
async def test_articles_from_a_long_break_are_not_posted(world):
    world.site.rows = [raw(1, "Stary news", age_hours=49)]
    cog = world.make()
    cog._since = NOW - dt.timedelta(days=30)
    assert await cog.check() == 0


@runs
async def test_an_article_that_could_not_be_sent_is_tried_again(world):
    world.site.rows = [SWTOR]
    world.channel.send_error = RuntimeError("refused")
    cog = world.make()
    with pytest.raises(RuntimeError):
        await cog.check()
    world.channel.send_error = None
    assert await cog.check() == 1


@runs
async def test_the_full_list_is_fetched_only_when_something_is_new(world):
    cog = world.make()
    await cog.check()
    assert [call["per_page"] for call in world.site.calls] == [str(mod.ARTICLES)]


@runs
async def test_an_unreadable_state_file_starts_from_now(world):
    Path(mod.STATE_FILE).write_text("{broken", encoding="utf-8")
    world.site.rows = [SWTOR]
    assert await world.make(first_run=True).check() == 0


# ---------- the card ----------

@runs
async def test_the_card_shows_title_lead_and_picture(world):
    picture = "https://altermmo.pl/wp-content/uploads/exodus.jpg"
    world.site.rows = [raw(1, "Exodus &#8211; zwiastun", lead="<p>Demo &amp; data.</p>", image=picture)]
    await world.make().check()
    (card,) = world.channel.cards
    assert card.title == "Exodus – zwiastun"
    assert card.description == "Demo & data."
    assert card.url == "https://altermmo.pl/news-1/"
    # Uploaded, not linked: Discord cannot fetch anything from the site.
    assert card.image.url == "attachment://altermmo-1.jpg"
    (file,) = world.channel.files
    assert file.filename == "altermmo-1.jpg"
    assert file.fp.read() == b"jpeg bytes"


@runs
async def test_a_picture_that_cannot_be_had_does_not_stop_the_news(world):
    world.site.picture = TimeoutError()
    world.site.rows = [raw(1, "Exodus", image="https://altermmo.pl/exodus.jpg")]
    assert await world.make().check() == 1
    assert world.channel.files == [None]
    assert world.channel.cards[0].image.url is None


@pytest.mark.parametrize("media", [None, [], [{"code": "rest_post_invalid_id"}]])
@runs
async def test_an_article_without_a_picture_is_posted_too(world, media):
    row = raw(1, "Bez obrazka")
    if media is not None:
        row["_embedded"]["wp:featuredmedia"] = media
    world.site.rows = [row]
    assert await world.make().check() == 1
    assert world.channel.cards[0].image.url is None
