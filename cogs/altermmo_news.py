# -*- coding: utf-8 -*-
"""
News from altermmo.pl -> links on linki-newsy.

Every CHECK_MINUTES the site's own API (WordPress, no key needed) is asked for the
latest articles of the category "Aktualności". The link of every new one goes to the
channel, oldest first, with a card (embed) Horus makes himself: title, lead, picture.
Discord cannot read altermmo.pl: since the middle of November 2026 links to it get no
preview, and a picture only linked in a card stays empty (0x0). So Horus downloads the
picture and uploads it with the message. A news whose picture cannot be had is posted
without one. The link is in <...>, so there will not be two cards should Discord start
to read the site again.

A news is left out when the channel already has it. The channel's last RECENT_DAYS
are read before anything is posted, and that is what "already" means - not only
Horus's own posts, but also what members shared:
- the same link, or
- the same topic under another link (functions/news_topics.py): the site sometimes
  writes about one thing twice, and members often post the trailer first.
What was left out, and because of which message, is in the log.

STATE_FILE remembers which articles are settled, so a link a moderator deletes is
not posted again, and a left out news stays left out. Without the file (the first
run) Horus starts from now on: older articles are not posted. After Horus was off,
articles up to MAX_AGE old are caught up with.

The state is saved after the message is sent. Should Horus stop in between, the next
round finds the link on the channel and only writes it down.
"""

from __future__ import annotations

import datetime as dt
import html
import io
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands, tasks

from functions.news_topics import (
    MIN_SCORE_ARTICLE,
    MIN_SCORE_LINK,
    Topic,
    Weights,
    compare,
)

logger = logging.getLogger(__name__)

# 🔥│linki-newsy
CHANNEL_ID = 687199567669624873

API_URL = "https://altermmo.pl/wp-json/wp/v2/posts"
# "Aktualności": where the news are published. Guides, top lists and videos have
# other categories.
CATEGORY_ID = 85
SITE = "altermmo.pl"

CHECK_MINUTES = 10
REQUEST_TIMEOUT_SECONDS = 30

# How far back the channel is searched for the same link or topic.
RECENT_DAYS = 5

# An article older than this is not posted any more (Horus was off for long).
MAX_AGE = dt.timedelta(days=2)

# How many articles are read: the newest are posted, all of them say which words
# are common in news (the API gives at most 100 at once).
ARTICLES = 100
# How many are looked at to see whether there is anything new at all.
PEEK = 30

# The altermmo.pl card's colour, the one Horus uses for his other cards.
CARD_COLOR = 0x34C6EB
# Discord's own limits.
MAX_CARD_TITLE = 256
MAX_CARD_TEXT = 4096

# The types Discord shows, and the file name's ending for each.
IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
# Discord takes 10 MB; the site's pictures have some 0.2 MB.
MAX_IMAGE_BYTES = 8 * 1024 * 1024

# The descriptions of videos are long and end with adverts and links.
MAX_DESCRIPTION = 300

STATE_FILE = "altermmo_news.json"

_LINK = re.compile(r"https?://[^\s<>()\[\]\"']+")
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Article:
    id: int
    published: dt.datetime
    link: str
    title: str
    lead: str
    tags: Tuple[str, ...]
    image: Optional[str] = None

    @classmethod
    def from_api(cls, raw: dict) -> "Article":
        embedded = raw.get("_embedded", {})
        groups = embedded.get("wp:term", [])
        # Without a picture the list is missing, or holds an error.
        pictures = embedded.get("wp:featuredmedia") or [{}]
        return cls(
            id=int(raw["id"]),
            published=_utc(raw["date_gmt"]),
            link=raw["link"],
            title=_plain(raw["title"]["rendered"]),
            lead=_plain(raw["excerpt"]["rendered"]),
            tags=tuple(
                html.unescape(term["name"])
                for group in groups
                for term in group
                if term.get("taxonomy") == "post_tag"
            ),
            image=pictures[0].get("source_url") or None,
        )

    @property
    def topic(self) -> Topic:
        return Topic.of(self.title, self.lead, self.tags)

    def card(self, picture: Optional[discord.File] = None) -> discord.Embed:
        card = discord.Embed(
            title=self.title[:MAX_CARD_TITLE],
            url=self.link,
            description=self.lead[:MAX_CARD_TEXT] or None,
            color=CARD_COLOR,
        )
        if picture is not None:
            card.set_image(url=f"attachment://{picture.filename}")
        return card


@dataclass(frozen=True)
class Posted:
    """One message of the channel, as far as it matters here."""

    message_id: int
    links: Tuple[str, ...]            # normalized
    topics: Tuple[Tuple[Topic, float], ...]  # with the score that makes it the same


def _utc(text: str) -> dt.datetime:
    moment = dt.datetime.fromisoformat(text)
    return moment.replace(tzinfo=dt.timezone.utc) if moment.tzinfo is None else moment


def _plain(markup: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", markup)).split())


def normalize_link(url: str) -> str:
    """One spelling of an address: no scheme, www, query or closing slash."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    link = f"{host}{parts.path.rstrip('/').lower()}"
    # Only on our site is the query always decoration; on YouTube it is the video.
    return link if host == SITE or not parts.query else f"{link}?{parts.query}"


def read_message(message, articles: Dict[str, Article]) -> Posted:
    """The links of a message and what it is about. `articles` is by link."""
    addresses = _LINK.findall(message.content or "")
    addresses += [embed.url for embed in message.embeds if embed.url]
    links = tuple(dict.fromkeys(normalize_link(address) for address in addresses))

    topics: List[Tuple[Topic, float]] = [
        (articles[link].topic, MIN_SCORE_ARTICLE) for link in links if link in articles
    ]
    if links and not topics:
        titles = [_LINK.sub(" ", message.content or "")]
        titles += [embed.title for embed in message.embeds if embed.title]
        leads = [
            embed.description[:MAX_DESCRIPTION]
            for embed in message.embeds
            if embed.description
        ]
        # A post on x.com has no title, only a description: that is the headline.
        if not any(title.strip() for title in titles):
            titles, leads = leads, []
        topic = Topic.of(" ".join(titles), " ".join(leads))
        if topic.text:
            topics.append((topic, MIN_SCORE_LINK))

    return Posted(message_id=message.id, links=links, topics=tuple(topics))


def already_there(
    article: Article, posted: List[Posted], weights: Weights
) -> Optional[str]:
    """Why the article is not news for the channel any more, or None."""
    link = normalize_link(article.link)
    topic = article.topic
    for message in posted:
        if link in message.links:
            return f"the link is in message {message.message_id}"
        for other, enough in message.topics:
            match = compare(topic, other, weights)
            if match is not None and match.score >= enough:
                return f"the topic is in message {message.message_id} ({match})"
    return None


class AlterMMONews(commands.Cog, name="altermmo_news"):
    def __init__(self, bot):
        self.bot = bot
        self._since: Optional[dt.datetime] = None
        self._settled: Dict[int, str] = {}   # article id -> when it was published
        self._load_state()

    def _now(self) -> dt.datetime:
        return discord.utils.utcnow()

    # ---------- life cycle ----------

    def cog_unload(self) -> None:
        self.check_loop.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # on_ready arrives again after every reconnect.
        if not self.check_loop.is_running():
            self.check_loop.start()

    @tasks.loop(minutes=CHECK_MINUTES)
    async def check_loop(self) -> None:
        try:
            await self.check()
        except Exception:
            logger.exception("AlterMMO news: the check failed; the next one tries again.")

    @check_loop.before_loop
    async def _before_check_loop(self) -> None:
        await self.bot.wait_until_ready()

    # ---------- state ----------

    def _load_state(self) -> None:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as file:
                state = json.load(file)
            self._since = _utc(state["since"])
            self._settled = {int(key): str(value) for key, value in state["settled"].items()}
        except FileNotFoundError:
            pass
        except Exception as error:
            logger.warning(
                "AlterMMO news: %s is unreadable (%s); starting from now on.",
                STATE_FILE,
                error,
            )
            self._since, self._settled = None, {}

    def _save_state(self) -> None:
        """Raises: without the note the same news could be posted again."""
        temporary = f"{STATE_FILE}.tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(
                {
                    "since": self._since.isoformat(),
                    "settled": {str(key): value for key, value in self._settled.items()},
                },
                file,
                indent=2,
            )
        os.replace(temporary, STATE_FILE)

    def _settle(self, article: Article) -> None:
        self._settled[article.id] = article.published.isoformat()
        # Articles past MAX_AGE are never looked at again, so neither are their notes.
        oldest = self._now() - 2 * MAX_AGE
        self._settled = {
            key: value for key, value in self._settled.items() if _utc(value) > oldest
        }
        self._save_state()

    def _is_new(self, article_id: int, published: dt.datetime) -> bool:
        return (
            article_id not in self._settled
            and published >= self._since
            and published > self._now() - MAX_AGE
        )

    # ---------- the site ----------

    async def _get(self, **params) -> list:
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                API_URL, params={"categories": str(CATEGORY_ID), **params}
            ) as response:
                response.raise_for_status()
                return await response.json()

    async def _anything_new(self) -> bool:
        rows = await self._get(per_page=str(PEEK), _fields="id,date_gmt")
        return any(self._is_new(int(row["id"]), _utc(row["date_gmt"])) for row in rows)

    async def _fetch_articles(self) -> List[Article]:
        rows = await self._get(
            per_page=str(ARTICLES),
            _embed="wp:term,wp:featuredmedia",
            _fields="id,date_gmt,link,title,excerpt,_links,_embedded",
        )
        return [Article.from_api(row) for row in rows]

    async def _download(self, url: str) -> Tuple[str, bytes]:
        """The type and the content. Raises when it is not a picture Discord takes."""
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                if response.content_type not in IMAGE_TYPES:
                    raise ValueError(f"not a picture: {response.content_type}")
                content = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    content += chunk
                    if len(content) > MAX_IMAGE_BYTES:
                        raise ValueError("the picture is too big")
                return response.content_type, bytes(content)

    async def _picture(self, article: Article) -> Optional[discord.File]:
        if not article.image:
            return None
        try:
            kind, content = await self._download(article.image)
        except Exception as error:
            logger.warning(
                "AlterMMO news: no picture for %s: %s: %s",
                article.link,
                type(error).__name__,
                error,
            )
            return None
        return discord.File(
            io.BytesIO(content), filename=f"altermmo-{article.id}.{IMAGE_TYPES[kind]}"
        )

    # ---------- the check ----------

    async def check(self) -> int:
        """Post what is new. Returns how many links were sent."""
        if self._since is None:
            self._since = self._now()
            self._save_state()
            logger.info("AlterMMO news: first run, posting what is published from now on.")

        if not await self._anything_new():
            return 0

        articles = await self._fetch_articles()
        new = sorted(
            (article for article in articles if self._is_new(article.id, article.published)),
            key=lambda article: (article.published, article.id),
        )
        channel = self.bot.get_channel(CHANNEL_ID) or await self.bot.fetch_channel(CHANNEL_ID)

        # Read before anything is sent: when this fails, nothing is posted blindly.
        by_link = {normalize_link(article.link): article for article in articles}
        posted = [
            read_message(message, by_link)
            async for message in channel.history(
                limit=None, after=self._now() - dt.timedelta(days=RECENT_DAYS)
            )
        ]
        weights = Weights(f"{article.title} {article.lead}" for article in articles)

        sent = 0
        for article in new:
            reason = already_there(article, posted, weights)
            if reason is None:
                picture = await self._picture(article)
                message = await channel.send(
                    f"<{article.link}>",
                    embed=article.card(picture),
                    allowed_mentions=discord.AllowedMentions.none(),
                    **({"file": picture} if picture is not None else {}),
                )
                sent += 1
                logger.info("AlterMMO news: posted %s", article.link)
                # The next article of this round is compared with this one too.
                posted.append(
                    Posted(
                        message_id=message.id,
                        links=(normalize_link(article.link),),
                        topics=((article.topic, MIN_SCORE_ARTICLE),),
                    )
                )
            else:
                logger.info("AlterMMO news: left out %s - %s", article.link, reason)
            self._settle(article)
        return sent


async def setup(bot):
    await bot.add_cog(AlterMMONews(bot))
