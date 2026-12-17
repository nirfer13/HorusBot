# -*- coding: utf-8 -*-
"""
Is this news about the same thing as that one? (used by cogs/altermmo_news.py)

Two headlines about one event rarely share a link and often not even a language:
"XL Games ma planować redukcję zespołu ArcheAge Chronicles do około 30 osób" and
"Według MTN w XLGAMES ma zostać około 30 osób". On the other hand two different
news about one game share its whole name. So a text is split in two:

- the SUBJECT: the game or studio, known from the article's tags on altermmo.pl;
- the EVENT: every other word. Short common words are dropped, Polish endings are
  cut off, and the words news are made of are folded into one concept in both
  languages (premiera / launch / release, zwolnienia / redukcja / layoffs...).

Same topic = the same subject AND enough of the event in common, added up into one
score. A rare word ("infiltrator") weighs more than one that is in every other
headline ("premiera"), and so does a game that is rarely written about: two posts
about Exodus in one week are far likelier to be one story than two about WoW. The
weights come from the site's own latest articles. A word counts in full when both
titles have it and for little when it is only somewhere in the lead.

The limits were set on the site's 150 articles before 2026-12-17 and on what
members posted on linki-newsy at that time; tests/test_altermmo_news.py keeps the
real pairs. Known miss: a foreign headline that shares nothing but the game's name
("Lumisar - A New MMORPG") is taken for another topic, so the link is posted.

Plain text in, plain answers out: no Discord and no network here.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

# The score from which two texts are one topic. An article of altermmo.pl brings
# its title, lead and tags, so more words meet by chance than in somebody's link
# with only a (usually English) title.
MIN_SCORE_ARTICLE = 12.0
MIN_SCORE_LINK = 8.5

# What a shared word counts for, by where it stands.
IN_BOTH_TITLES = 1.0
IN_ONE_TITLE = 0.6
IN_NO_TITLE = 0.2

# Polish endings are cut by keeping the beginning of a word.
STEM_LENGTH = 6

# Tags that name a genre, a platform or a kind of article, not a subject.
GENERIC_TAGS = frozenset({
    "mmorpg", "mmo", "rpg", "arpg", "action rpg", "hack and slash", "fps", "moba",
    "survival", "sandbox", "gacha", "indie", "science fiction", "fantasy", "vr",
    "pvp", "pve", "pvpve", "free to play", "steam", "epic games store", "discord",
    "youtube", "pc", "playstation", "playstation 5", "ps5", "xbox", "xbox series x",
    "nintendo switch", "nintendo switch 2", "android", "ios", "mobile", "rankingi",
    "beta testy", "beta", "testy", "wczesny dostep", "early access", "premiera",
    "aktualizacja", "dodatek", "hardcore", "unity", "unreal engine",
    "unreal engine 5", "prywatny serwer", "prywatne serwery", "addon", "dlss 5",
})

# Short names people (and headlines) use, written out. Applied to folded text.
ALIASES: Tuple[Tuple[str, str], ...] = (
    (r"wow", "world of warcraft"),
    (r"poe ?2", "path of exile 2"),
    (r"poe", "path of exile"),
    (r"gw ?([123])", r"guild wars \1"),
    (r"eso", "the elder scrolls online"),
    (r"swtor", "star wars the old republic"),
    (r"lotro", "the lord of the rings online"),
    (r"ff ?(?:xiv|14)", "final fantasy xiv"),
    (r"final fantasy 14", "final fantasy xiv"),
    (r"bdo", "black desert"),
    (r"aoc", "ashes of creation"),
    (r"l2", "lineage 2"),
    (r"lineage ii", "lineage 2"),
    (r"osrs", "old school runescape"),
    (r"rs ?([34])", r"runescape \1"),
    (r"wwm", "where winds meet"),
    (r"the witcher", "wiedzmin"),
    (r"witcher", "wiedzmin"),
    (r"ea", "electronic arts"),
    (r"xl games", "xlgames"),
    (r"nc soft", "ncsoft"),
)

# One concept, its beginnings of words in Polish and English.
CONCEPTS: Dict[str, Tuple[str, ...]] = {
    "#premiera": ("premier", "launch", "releas", "debiut", "zadebiut", "wystart", "wyjdzie"),
    "#opoznienie": ("opozn", "opozni", "delay", "postpon", "przeloz", "przesun"),
    "#zwolnienia": ("zwoln", "redukc", "restrukt", "layoff", "laid", "restruct", "downsiz"),
    "#zamkniecie": ("zamkni", "zamyka", "shut", "sunset", "closing", "closure"),
    "#zwiastun": ("zwiast", "trailer", "teaser"),
    "#dodatek": ("dodat", "expans"),
    "#aktualizacja": ("aktualiz", "updat", "patch", "latk"),
    "#sezon": ("sezon", "season"),
    "#serwer": ("serwer", "server"),
    "#klasa": ("klas", "class"),
    "#loch": ("loch", "dungeon"),
    "#rajd": ("rajd", "raid"),
    "#sprzedaz": ("sprzed", "sold", "sale", "sell"),
    "#kopie": ("kopi", "copies"),
    "#darmowy": ("darmow", "free"),
    "#test": ("test", "playtest", "bet"),
    "#gracze": ("gracz", "player"),
    "#zespol": ("zespol", "team", "staff", "employe", "pracownik", "osob", "osoby", "people", "developers"),
    "#przejecie": ("przejec", "przejm", "acqui", "kupuj", "takeover"),
    "#ranking": ("rankin",),
    "#bot": ("bot",),
    "#poziom": ("poziom", "level"),
    "#smierc": ("smierc", "death", "permadeath"),
    "#waluta": ("walut", "currenc"),
    "#zlota": ("zlot", "gold"),
    "#ekonomia": ("ekonom", "econom"),
    "#wspolpraca": ("wspolpr", "collab", "crossover"),
    "#m01": ("styczn", "stycze", "januar"),
    "#m02": ("lutego", "lutym", "luty", "februar"),
    "#m03": ("marca", "marcu", "marzec", "march"),
    "#m04": ("kwietn", "kwiecie", "april"),
    "#m05": ("maja", "maju"),
    "#m06": ("czerwc", "czerwie", "june"),
    "#m07": ("lipca", "lipcu", "lipiec", "july"),
    "#m08": ("sierpn", "sierpie", "august"),
    "#m09": ("wrzesn", "wrzesie", "septem"),
    "#m10": ("pazdzier", "octob"),
    "#m11": ("listopad", "novemb"),
    "#m12": ("grudn", "grudzie", "decemb"),
}
# Prefixes this short are whole words plus a short ending ("bot", "boty"), not
# the beginning of anything longer ("bottom").
_EXACTISH = 3

STOP_WORDS = frozenset("""
    oraz albo ale aby zeby czy dla jak jako jest juz lub nad nie niz pod podczas
    poza przed przez przy sie tak tam ten tego tej tym tych tylko wiecej
    bardzo bedzie beda byl byla bylo byly moze maja miec moga mozna nowy nowa nowe
    nowych nowego nowej nowym nowymi ktory ktora ktore ktorych ktorzy swoje swoj
    wobec wedlug okolo ponad nawet kolejne kolejna kolejny oto wraz wszystko
    wszystkich takze tez bez nadal dotyczy dotycza przede wszystkim wsrod byc
    pierwszy pierwsza pierwsze trafi trafia otrzyma otrzymal otrzymala
    otrzymalo otrzymuje zapowiada zapowiedziane zapowiedziany zapowiedziana
    prezentuje przedstawia pokazuje rozwija wprowadzi wprowadza zmiany zmian zmiana
    tworcy tworcow studio gra gry gre grze gier rok roku lat news newsy
    the and for with from that this these those will has have had are was were been
    its their his her our your you they about into over after before more most new
    first gets get getting game games gaming says said announces announced announce
    reveals revealed reveal changes coming official officially now when what how why
    mmo mmos mmorpg mmorpgs rpg online com www html
    strona grach multiplayer alternatywnej rzeczywistosci
""".split())


def fold(text: str) -> str:
    """Lower case, no diacritics, anything but letters and digits is a space."""
    text = text.replace("ł", "l").replace("Ł", "L")
    text = "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    ).lower()
    text = re.sub(r"[’'`]s\b", "", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def expand(text: str) -> str:
    """`fold`, with the short names of games written out."""
    folded = fold(text)
    for short, full in ALIASES:
        folded = re.sub(rf"\b{short}\b", full, folded)
    return folded


def _word_key(word: str) -> Optional[str]:
    if word in STOP_WORDS:
        return None
    if word.isdigit():
        # A lone digit or a year says nothing about the event.
        return None if len(word) < 2 or re.fullmatch(r"20[2-3]\d", word) else word
    if len(word) < 3:
        return None
    for concept, beginnings in CONCEPTS.items():
        for beginning in beginnings:
            if word.startswith(beginning) and (
                len(beginning) > _EXACTISH or len(word) <= len(beginning) + 2
            ):
                return concept
    return word[:STEM_LENGTH]


def words_of(expanded: str) -> FrozenSet[str]:
    keys = (_word_key(word) for word in expanded.split())
    return frozenset(key for key in keys if key)


def _contains(expanded: str, name: str) -> bool:
    """Also as one word, the way a hashtag has it (#ArcheAgeChronicles)."""
    padded = f" {expanded} "
    return f" {name} " in padded or f" {name.replace(' ', '')} " in padded


@dataclass(frozen=True)
class Topic:
    """A text ready to be compared: the title, and the title with its lead."""

    title: str
    text: str
    subjects: Tuple[str, ...] = ()

    @classmethod
    def of(cls, title: str, lead: str = "", tags: Iterable[str] = ()) -> "Topic":
        text = f"{expand(title)} {expand(lead)}".strip()
        subjects: List[str] = []
        for tag in tags:
            if fold(tag) in GENERIC_TAGS:
                continue
            name = expand(tag)
            # Tags also name what is only related: one counts when the text
            # really says it.
            if name and name not in subjects and _contains(text, name):
                subjects.append(name)
        return cls(title=expand(title), text=text, subjects=tuple(subjects))


def _event(expanded: str, names: Sequence[str]) -> FrozenSet[str]:
    """The words left when the names are taken out."""
    for name in sorted(names, key=len, reverse=True):
        joined = name.replace(" ", "")
        expanded = re.sub(rf"\b(?:{re.escape(name)}|{joined})\b", " ", expanded)
    return words_of(expanded)


class Weights:
    """How telling a word or a name is: the rarer in the site's latest articles,
    the more."""

    def __init__(self, texts: Iterable[str] = ()):
        self._texts = [expand(text) for text in texts]
        self._seen = Counter(
            word for text in self._texts for word in words_of(text)
        )

    def _rarity(self, seen: int) -> float:
        return 1.0 + math.log((len(self._texts) + 1) / (seen + 1))

    def word(self, word: str) -> float:
        return self._rarity(self._seen[word])

    def name(self, name: str) -> float:
        return self._rarity(sum(_contains(text, name) for text in self._texts))


@dataclass(frozen=True)
class Match:
    subject: str              # "" when the article names no game or studio
    shared: Tuple[str, ...]
    score: float

    def __str__(self) -> str:
        return f"{self.subject or '-'} / {', '.join(self.shared)} / {self.score:.1f}"


def compare(news: Topic, other: Topic, weights: Weights) -> Optional[Match]:
    """What two texts have in common, or None when they are about different games
    (or share the game and nothing else)."""
    shared_names = [name for name in news.subjects if _contains(other.text, name)]
    if news.subjects and not shared_names:
        return None

    names = tuple({*news.subjects, *other.subjects})
    shared = _event(news.text, names) & _event(other.text, names)
    if not shared:
        return None

    title, other_title = _event(news.title, names), _event(other.title, names)
    score = 0.0
    for word in shared:
        titles = (word in title) + (word in other_title)
        place = (IN_NO_TITLE, IN_ONE_TITLE, IN_BOTH_TITLES)[titles]
        score += place * weights.word(word)

    subject = max(shared_names, key=weights.name, default="")
    if subject:
        score += weights.name(subject)
    return Match(subject=subject, shared=tuple(sorted(shared)), score=score)
