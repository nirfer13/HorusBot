# -*- coding: utf-8 -*-
"""Links to altermmo.pl news on linki-newsy (cogs/altermmo_news.py), and how Horus tells
that a topic is already there (functions/news_topics.py).

The headlines are real: articles of the site and what members posted in December 2026.
No network and no Discord.

Run from the repo root: python -m pytest tests/test_altermmo_news.py
"""

import asyncio
import datetime as dt
import functools
import json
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


def raw(article_id, title, tags=(), lead="", *, age_hours=1.0, link=None, image=None):
    published = NOW - dt.timedelta(hours=age_hours)
    media = {"wp:featuredmedia": [{"source_url": image}]} if image else {}
    return {
        "id": article_id,
        "date_gmt": published.strftime("%Y-%m-%dT%H:%M:%S"),
        "link": link or f"https://altermmo.pl/news-{article_id}/",
        "title": {"rendered": title},
        "excerpt": {"rendered": lead},
        "_embedded": {**media, "wp:term": [
            [{"taxonomy": "category", "name": "Aktualności"}],
            [{"taxonomy": "post_tag", "name": tag} for tag in tags],
        ]},
    }


# The site's 100 latest news on 2026-12-17: all of them say which words are common.
ARTICLES = {
    row["id"]: row
    for row in json.loads((ROOT / "tests" / "altermmo_articles.json").read_text("utf-8"))
}


def real(article_id, *, age_hours):
    row = ARTICLES[article_id]
    return raw(article_id, row["title"], row["tags"], row["lead"], age_hours=age_hours)


XL_FIRST = real(31895, age_hours=8)         # Według MTN w XLGAMES ma zostać około 30 osób...
XL_AGAIN = real(32032, age_hours=4)         # XL Games ma planować redukcję zespołu...
SWTOR = real(31897, age_hours=1)            # The Old Republic 8.0 Masters of the Force już w grze
EXODUS = real(31878, age_hours=1)           # Exodus z nowym zwiastunem
DRAKANTOS = real(31801, age_hours=1)        # Drakantos zapowiada płatny Early Access
NEW_WORLD = real(31823, age_hours=1)        # NUI odtwarza New World na Unreal Engine 5
HARDCORE = real(32035, age_hours=1)         # Tryb Hardcore trafi do World of Warcraft Forever
DISCORD_RANKING = real(32049, age_hours=2)  # World of Warcraft Forever na 11. miejscu...
INFILTRATOR = real(31868, age_hours=1)      # Path of Exile 2 przedstawia Infiltratora
ASSASSIN = real(31866, age_hours=3)         # Path of Exile 2 prezentuje Ascendancy Assassin


# ---------- fakes ----------

def embed(title=None, url=None, description=None):
    return SimpleNamespace(title=title, url=url, description=description)


_ids = iter(range(5000, 9000))


def message(content, *embeds, age_days=0.5):
    return SimpleNamespace(
        id=next(_ids), content=content, embeds=list(embeds),
        created_at=NOW - dt.timedelta(days=age_days))


def video(title, age_days=0.5, code="abc"):
    link = f"https://www.youtube.com/watch?v={code}"
    return message(link, embed(title, link), age_days=age_days)


class FakeChannel:
    def __init__(self, messages=()):
        self.messages = list(messages)
        self.sent = []
        self.cards = []
        self.files = []
        self.history_error = None
        self.send_error = None

    def history(self, *, limit=100, after=None):
        assert limit is None, "the default limit would hide older messages"

        async def read():
            if self.history_error:
                raise self.history_error
            for one in self.messages:
                if one.created_at > after:
                    yield one

        return read()

    async def send(self, content, embed=None, file=None, allowed_mentions=None):
        if self.send_error:
            raise self.send_error
        assert content.startswith("<") and content.endswith(">"), "no second preview"
        self.sent.append(content.strip("<>"))
        self.cards.append(embed)
        self.files.append(file)
        one = message(content, embed, age_days=0)
        self.messages.append(one)
        return one


class Site:
    def __init__(self):
        self.rows = []
        self.calls = []
        self.picture = ("image/jpeg", b"jpeg bytes")

    async def get(self, **params):
        self.calls.append(params)
        shown = {row["id"] for row in self.rows}
        older = [real(one, age_hours=24 * 20) for one in ARTICLES if one not in shown]
        rows = sorted(self.rows, key=lambda row: row["date_gmt"], reverse=True) + older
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
    world.site.rows = [HARDCORE, XL_FIRST, DISCORD_RANKING]
    await world.make().check()
    assert world.channel.sent == [link(XL_FIRST), link(DISCORD_RANKING), link(HARDCORE)]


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
    world.channel.messages.clear()
    assert await world.make().check() == 0


@runs
async def test_sent_but_not_written_down_is_not_sent_again(world):
    world.site.rows = [SWTOR]
    world.channel.messages = [message(link(SWTOR), age_days=0)]
    assert await world.make().check() == 0


@runs
async def test_articles_from_a_long_break_are_not_posted(world):
    world.site.rows = [raw(1, "Stary news", age_hours=49)]
    cog = world.make()
    cog._since = NOW - dt.timedelta(days=30)
    assert await cog.check() == 0


@runs
async def test_nothing_is_sent_when_the_channel_cannot_be_read(world):
    world.site.rows = [SWTOR]
    world.channel.history_error = RuntimeError("Discord is down")
    cog = world.make()
    with pytest.raises(RuntimeError):
        await cog.check()
    assert world.channel.sent == []
    world.channel.history_error = None
    assert await cog.check() == 1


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
    assert [call["per_page"] for call in world.site.calls] == [str(mod.PEEK)]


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


# ---------- the same link ----------

@pytest.mark.parametrize("spelling", [
    "https://altermmo.pl/news-31897/",
    "https://www.altermmo.pl/news-31897",
    "http://altermmo.pl/news-31897/?utm_source=x#komentarze",
    "patrzcie <https://altermmo.pl/news-31897/>",
])
@runs
async def test_a_link_a_member_posted_is_not_repeated(world, spelling):
    world.channel.messages = [message(spelling)]
    world.site.rows = [SWTOR]
    assert await world.make().check() == 0


def test_videos_differ_by_their_query():
    assert mod.normalize_link("https://www.youtube.com/watch?v=a") != \
        mod.normalize_link("https://www.youtube.com/watch?v=b")


# ---------- the same topic ----------

@runs
async def test_the_site_writing_twice_about_one_thing_gives_one_link(world):
    world.site.rows = [XL_AGAIN, XL_FIRST]
    await world.make().check()
    assert world.channel.sent == [link(XL_FIRST)]


@runs
async def test_the_topic_is_remembered_between_checks(world):
    world.site.rows = [XL_FIRST]
    cog = world.make()
    await cog.check()
    world.site.rows.append(XL_AGAIN)
    assert await cog.check() == 0


@pytest.mark.parametrize("title, article", [
    ("STAR WARS: The Old Republic - Game Update 8.0 ‘Masters of the For...", SWTOR),
    ("Exodus - Official Gameplay Trailer | The Game Awards 2026", EXODUS),
    ("Drakantos - Devlog – Early Access, Djinn World, Hellgate and more...", DRAKANTOS),
    ("NUWE — New World: Aeternum Rebuilt on Unreal Engine 5 | First Gam...", NEW_WORLD),
])
@runs
async def test_a_member_was_first(world, title, article):
    world.channel.messages = [video(title, age_days=3)]
    world.site.rows = [article]
    assert await world.make().check() == 0


@runs
async def test_a_post_on_x_is_read_from_its_description(world):
    address = "https://x.com/SWTOR/status/1"
    world.channel.messages = [message(
        address, embed(None, address, "Star Wars: The Old Republic 8.0 Masters of the Force is live!"))]
    world.site.rows = [SWTOR]
    assert await world.make().check() == 0


@runs
async def test_a_game_named_by_a_hashtag(world):
    address = "https://x.com/ArcheAgeChron/status/2"
    world.channel.messages = [message(
        address, embed(None, address, "XLGAMES layoffs: 30 people left \\#ArcheAgeChronicles"))]
    world.site.rows = [XL_AGAIN]
    assert await world.make().check() == 0


@runs
async def test_an_old_post_does_not_count(world):
    world.channel.messages = [video("Exodus - Official Gameplay Trailer", age_days=mod.RECENT_DAYS + 1)]
    world.site.rows = [EXODUS]
    assert await world.make().check() == 1


# ---------- another topic ----------

@pytest.mark.parametrize("earlier, article", [
    (INFILTRATOR, ASSASSIN),
    (DISCORD_RANKING, HARDCORE),
])
@runs
async def test_two_news_about_one_game_are_both_posted(world, earlier, article):
    world.site.rows = [earlier, article]
    await world.make().check()
    assert sorted(world.channel.sent) == sorted([link(earlier), link(article)])


@runs
async def test_unrelated_posts_do_not_hold_news_back(world):
    reminder = embed("Jak pisać newsy?", None, "Kanał poświęcony nowinkom ze świata gier online. World of Warcraft Forever Hardcore")
    world.channel.messages = [
        video("Undead Rogues Make No Sense 💀😂 | World of Warcraft #warcraft ...", code="a"),
        video("Silver Palace | House of Greed Promotional Trailer - A Pact Signed ...", code="b"),
        video("Warhammer 40,000: Darktide - Sisters Novitiate | Class Reveal Trailer", code="c"),
        message("", reminder),
        message("https://www.instagram.com/reel/DgYUaMPJAqw/"),
    ]
    world.site.rows = [HARDCORE, EXODUS, SWTOR]
    assert await world.make().check() == 3
