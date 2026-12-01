# -*- coding: utf-8 -*-
"""Zimowe klimacenie, edition 2: 500 XP once per person for a list of games, and a
green tick on the message that counted (cogs/winter_games_bonus.py).

The first part checks what counts as a list - no database needed. The second part runs
against a real PostgreSQL server, because "once per person" is the table's PRIMARY KEY
and "the claim and the XP together" is one transaction. Those tests are skipped when no
test server answers. The server is taken from HORUS_TEST_DATABASE_URL (default: the
local throw-away server on port 55432); a database named ``horus_winter_test_<pid>`` is
created there and dropped afterwards. NEVER point this at a production server.

Run from the repo root: python -m pytest tests/test_winter_games_bonus.py
"""

import asyncio
import datetime as dt
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asyncpg  # noqa: E402
import discord  # noqa: E402

from cogs import winter_games_bonus as mod  # noqa: E402

SERVER = os.environ.get(
    "HORUS_TEST_DATABASE_URL",
    "postgresql://tester@127.0.0.1:55432",
).rstrip("/")
DATABASE = f"horus_winter_test_{os.getpid()}"

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=UTC)          # mid-event
STOPPED = mod.SETTLE_UNTIL + dt.timedelta(seconds=1)        # the cog does nothing any more

ORGANISER, ANNA, BOLEK, CELINA, NEWCOMER = 1, 111, 222, 333, 444
STARTING_XP = {ORGANISER: ("alter", 900000), ANNA: ("anna_stara", 100), BOLEK: ("bolek", 4990), CELINA: ("celina", 0)}
TICK = "\N{WHITE HEAVY CHECK MARK}"


# ---------- fakes ----------

class FakeReaction:
    def __init__(self, emoji, me):
        self.emoji = emoji
        self.me = me


class FakeChannel:
    def __init__(self, channel_id=mod.CHANNEL_ID):
        self.id = channel_id
        self.messages = []
        self.history_calls = []
        self.history_error = None

    def history(self, *, limit=None, after=None, oldest_first=None):
        self.history_calls.append((limit, getattr(after, "id", None), oldest_first))

        async def read():
            if self.history_error is not None:
                raise self.history_error
            for message in sorted(self.messages, key=lambda m: m.id):
                if after is None or message.id > after.id:
                    yield message

        return read()


_next_id = [mod.OPENING_MESSAGE_ID]


def message(author_id, content, *, name=None, channel=None, bot=False, message_id=None, reply_to=None, **fields):
    """A message as discord.py hands it over, with only what the cog reads."""
    if message_id is None:
        _next_id[0] += 1000
        message_id = _next_id[0]
    kind = discord.MessageType.reply if reply_to is not None else discord.MessageType.default
    made = SimpleNamespace(
        id=message_id,
        channel=channel if channel is not None else FakeChannel(),
        author=SimpleNamespace(id=author_id, name=name or f"user{author_id}", bot=bot),
        content=content,
        type=fields.pop("type", kind),
        mention_everyone=fields.pop("mention_everyone", False),
        role_mentions=fields.pop("role_mentions", []),
        reference=SimpleNamespace(message_id=getattr(reply_to, "id", None), resolved=reply_to) if reply_to is not None else None,
        webhook_id=fields.pop("webhook_id", None),
        created_at=fields.pop("created_at", NOW - dt.timedelta(minutes=1)),
        reactions=[],
        tick_attempts=0,
        tick_error=fields.pop("tick_error", None),
        tick_gate=fields.pop("tick_gate", None),
    )
    assert not fields, fields

    async def add_reaction(emoji):
        made.tick_attempts += 1
        if made.tick_gate is not None:
            await made.tick_gate.wait()
        if made.tick_error is not None:
            raise made.tick_error
        if not any(reaction.me and reaction.emoji == emoji for reaction in made.reactions):
            made.reactions.append(FakeReaction(emoji, True))

    made.add_reaction = add_reaction
    if channel is not None:
        channel.messages.append(made)
    return made


def discord_error(kind, status):
    return kind(SimpleNamespace(status=status, reason="test"), "test")


def ticked(seen):
    return [(reaction.emoji, reaction.me) for reaction in seen.reactions] == [(TICK, True)]


class FakeXpCog:
    def __init__(self, role_rewards=True, error=None):
        self.config = {"role_rewards_enabled": role_rewards}
        self.synced = []
        self.error = error

    async def _update_roles_for_users(self, discord_ids):
        if self.error is not None:
            raise self.error
        self.synced.append(set(discord_ids))


class FakeBot:
    def __init__(self, pool, channel=None, xp_cog=None, cached=True):
        self.pg_con = pool
        self.channel = channel if channel is not None else FakeChannel()
        self.xp_cog = xp_cog
        self.cached = cached
        self.fetched = 0

    def get_channel(self, channel_id):
        return self.channel if self.cached and channel_id == self.channel.id else None

    async def fetch_channel(self, channel_id):
        self.fetched += 1
        assert channel_id == self.channel.id
        return self.channel

    def get_cog(self, name):
        return self.xp_cog if name == "discord_xp" else None

    async def wait_until_ready(self):
        return None


def make_cog(pool, *, channel=None, xp_cog=None, now=NOW, cached=True, swept=True):
    """A new cog is also how a RESTART is simulated: nothing in memory survives.

    swept=True stands for "the start-up sweep of this process is over", which is when the
    listener starts settling messages; swept=False is Horus just after it connected.
    """
    cog = mod.WinterGamesBonus(FakeBot(pool, channel, xp_cog, cached))
    cog.clock = [now]
    cog._now = lambda: cog.clock[0]
    if swept:
        cog._first_sweep_done.set()
    return cog


# ---------- what counts as a list (no database) ----------

@pytest.mark.parametrize("content", [
    "Tibia ❤️",                                           # last year's shortest answers
    "METIN2",
    "Mu, kevin sam w domu",
    "1. Ashes of Creation",
    "1. HoMM 3\n2. WOW\n3. Stronghold",
    "Wiedźmin\nGothic \nCywilizacja VI",
    "1. **Red Dead Redemption 2** - świetna gierka <:peepocof:1062666939178160188>",
    "Zamierzam ograć Hogwarts Legacy https://store.steampowered.com/app/990080/",
    "<@291836779495948288> polecił mi Tibię",             # naming a person is not an announcement
    "1. Tibia\n2. WoW z gildią <@&700000000000000001>",   # a role typed by somebody who cannot ping it
    "@everyone gram w Tibię",                              # the same for @everyone: nobody was pinged
])
def test_a_message_with_text_is_a_list(content):
    assert mod.rejection_reason(message(ANNA, content)) is None


@pytest.mark.parametrize("content", [
    "",                                                    # a picture or a sticker alone
    "❤️",
    "<:peepocof:1062666939178160188> <a:red_alarm:1075426985578332180>",
    "https://store.steampowered.com/app/990080/",
    "<@291836779495948288>",
    "<#1448009813085655080> <t:1796166000:R>",
    "!!! ...",
    "x",
    "xd",                                                  # a remark, not a list
    "ok",
    "lol",
    "haha",
    "+1",
    "xd ❤️❤️❤️ <:peepocof:1062666939178160188> https://tenor.com/view/abc",   # padding does not count
    "L2",                                                  # shorter than anything handed in last year
    "WoW",
])
def test_a_message_that_is_too_short_is_not_a_list(content):
    assert mod.rejection_reason(message(ANNA, content)) == "too short"


def test_the_minimum_length_is_last_years_shortest_list():
    """The 42 lists of the 2025 edition, in letters and digits: the shortest was
    "Tibia ❤️" (5), then "METIN2" (6), then nothing under 15. The bar is the shortest one,
    so no list of last year would have been refused."""
    assert mod.MIN_WRITTEN_CHARACTERS == 5
    assert mod.written_characters("Tibia ❤️") == 5 and mod.written_characters("METIN2") == 6
    reason = mod.rejection_reason
    assert reason(message(ANNA, "Tibia ❤️")) is None
    assert reason(message(ANNA, "METIN2")) is None
    assert reason(message(ANNA, "Tibi ❤️")) == "too short"                # one letter less
    assert reason(message(ANNA, "1. L2")) == "too short"                   # 3
    assert reason(message(ANNA, "1. WoW")) == "too short"                  # 4
    assert reason(message(ANNA, "1. WoW 2. L2")) is None                   # 7


def test_written_characters_ignores_markup_and_links():
    assert mod.written_characters(None) == 0
    assert mod.written_characters("Tibia ❤️") == 5
    assert mod.written_characters("<:Siur:717731500883181710>") == 0
    assert mod.written_characters("https://example.com/abc WoW") == 3
    assert mod.written_characters("<@&1444369504951074929> <@!123> <#456> L2") == 2


def test_who_and_what_does_not_count():
    reason = mod.rejection_reason
    assert reason(message(ANNA, "Tibia", channel=FakeChannel(123))) == "another channel"
    assert reason(message(ANNA, "Tibia", bot=True)) == "not written by a person"
    assert reason(message(ANNA, "Tibia", webhook_id=5)) == "not written by a person"
    assert reason(message(ANNA, "Tibia", type=discord.MessageType.pins_add)) == "not an ordinary message"
    assert reason(message(ANNA, "Tibia", type=discord.MessageType.thread_created)) == "not an ordinary message"


def test_the_organisers_announcement_is_not_a_list():
    reason = mod.rejection_reason
    role = SimpleNamespace(id=1444369504951074929)
    assert reason(message(ORGANISER, "Zabawa trwa! @everyone", mention_everyone=True)) == "an announcement"
    # last year's announcement pinged the reward role
    assert reason(message(ORGANISER, "Ranga <@&1444369504951074929> dla wszystkich", role_mentions=[role])) == "an announcement"
    # the organiser's own list counts like anybody's
    assert reason(message(ORGANISER, "1. RDR2\n2. WoW")) is None


def test_a_reply_is_a_list_unless_it_comments_on_somebody_elses():
    reason = mod.rejection_reason
    opening = message(ORGANISER, "Oto rok później. Edycja 2.", message_id=1577251952985645222)
    ping = message(ORGANISER, "Zapraszam! @everyone", mention_everyone=True)
    bolek_list = message(BOLEK, "1. Gothic\n2. Tibia")
    anna_picture = message(ANNA, "")
    gone = SimpleNamespace(id=bolek_list.id + 1)             # a DeletedReferencedMessage: no author to judge by

    # people hand in a list by answering the organiser
    assert reason(message(ANNA, "1. Tibia", reply_to=opening)) is None
    assert reason(message(ANNA, "1. Tibia", reply_to=ping)) is None
    # a remark under somebody's list is not a list - and does not use up the person's one bonus
    assert reason(message(ANNA, "xd, też gram w Tibię", reply_to=bolek_list)) == "a reply to somebody's message"
    assert reason(message(ORGANISER, "dobra lista!", reply_to=bolek_list)) == "a reply to somebody's message"
    # adding to one's own post
    assert reason(message(ANNA, "a to moja lista: Tibia", reply_to=anna_picture)) is None
    # Discord does not say what was answered: the benefit of the doubt
    assert reason(message(ANNA, "1. Tibia", reply_to=gone)) is None
    unknown = message(ANNA, "1. Tibia", type=discord.MessageType.reply)
    assert unknown.reference is None and reason(unknown) is None


def test_only_this_editions_messages_count():
    reason = mod.rejection_reason
    # last year's lists and the two opening posts stay in the channel as an archive
    assert reason(message(ANNA, "Tibia", message_id=1448012295761428631)) == "older than this edition"
    assert reason(message(ORGANISER, "Oto rok później. Edycja 2.", message_id=1577251952985645222)) == "older than this edition"
    assert reason(message(ORGANISER, "Przy okazji jest archiwum", message_id=mod.OPENING_MESSAGE_ID)) == "older than this edition"
    assert reason(message(ANNA, "Tibia", message_id=mod.OPENING_MESSAGE_ID + 1)) is None


def test_a_list_must_be_written_before_new_year_in_poland():
    assert mod.EVENT_END == dt.datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    last_second = mod.EVENT_END - dt.timedelta(seconds=1)
    assert mod.rejection_reason(message(ANNA, "Tibia", created_at=last_second)) is None
    assert mod.rejection_reason(message(ANNA, "Tibia", created_at=mod.EVENT_END)) == "written after the event"
    # the cog itself goes quiet a day later
    assert mod.SETTLE_UNTIL == dt.datetime(2027, 1, 1, 23, 0, tzinfo=UTC)


def test_the_reward_as_announced():
    # "Każda poprawna wiadomość to +500 XP", in ❄️│zimowe-klimacenie, marked with a green tick
    assert mod.BONUS_XP == 500
    assert mod.CHANNEL_ID == 1448009813085655080
    assert mod.APPROVED_EMOJI == TICK == "✅"


def test_own_tick_is_recognised():
    seen = message(ANNA, "Tibia")
    assert not mod.has_own_tick(seen)
    seen.reactions.append(FakeReaction(TICK, False))        # somebody else's tick is not Horus's
    seen.reactions.append(FakeReaction("❤️", True))
    assert not mod.has_own_tick(seen)
    seen.reactions.append(FakeReaction(TICK, True))
    assert mod.has_own_tick(seen)


# ---------- the database ----------

async def _with_database(scenario):
    try:
        admin = await asyncpg.connect(f"{SERVER}/postgres", timeout=5)
    except Exception:  # noqa: BLE001 - no test server here
        pytest.skip("PostgreSQL test server is not reachable (see the module docstring).")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{DATABASE}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{DATABASE}"')
        pool = await asyncpg.create_pool(f"{SERVER}/{DATABASE}", min_size=1, max_size=6)
        try:
            await pool.execute(
                """
                CREATE TABLE chatters_information_discord (
                    chtr_id BIGINT PRIMARY KEY,
                    chtr_name TEXT,
                    xp BIGINT NOT NULL DEFAULT 0,
                    chatstreak INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await pool.executemany(
                "INSERT INTO chatters_information_discord (chtr_id, chtr_name, xp, chatstreak) "
                "VALUES ($1, $2, $3, 7)",
                [(key, *value) for key, value in STARTING_XP.items()],
            )
            return await scenario(pool)
        finally:
            # A test that fails while it still holds a connection (the ones that play
            # "another session") must not hang here: close() waits for every
            # connection to come back.
            try:
                await asyncio.wait_for(pool.close(), timeout=10)
            except asyncio.TimeoutError:
                pool.terminate()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{DATABASE}" WITH (FORCE)')
        await admin.close()


def run(scenario):
    return asyncio.run(_with_database(scenario))


async def xp_of(pool, discord_id):
    return await pool.fetchval("SELECT xp FROM chatters_information_discord WHERE chtr_id = $1", discord_id)


async def claims(pool):
    rows = await pool.fetch("SELECT edition, chtr_id, message_id, xp FROM discord_winter_games_bonus")
    return {row["chtr_id"]: (row["edition"], row["message_id"], row["xp"]) for row in rows}


async def tick_recorded(pool, discord_id):
    return await pool.fetchval(
        "SELECT ticked_at IS NOT NULL FROM discord_winter_games_bonus WHERE chtr_id = $1", discord_id
    )


async def table_exists(pool):
    return await pool.fetchval("SELECT to_regclass('discord_winter_games_bonus') IS NOT NULL")


def test_the_first_list_pays_500_xp_once_and_gets_the_tick():
    async def scenario(pool):
        xp_cog = FakeXpCog()
        cog = make_cog(pool, xp_cog=xp_cog)
        await cog.cog_load()
        first = message(ANNA, "1. Tibia\n2. WoW", name="anna")

        assert await cog.consider(first) == mod.GRANTED

        assert await xp_of(pool, ANNA) == 100 + 500
        row = await pool.fetchrow("SELECT chtr_name, chatstreak FROM chatters_information_discord WHERE chtr_id = $1", ANNA)
        assert (row["chtr_name"], row["chatstreak"]) == ("anna", 7)       # the streak is left alone
        assert await claims(pool) == {ANNA: (mod.EDITION, first.id, 500)}
        assert ticked(first) and await tick_recorded(pool, ANNA)
        assert xp_cog.synced == [{ANNA}]                                   # the rank follows the new total

        # a second list by the same person: nothing, and no tick on it
        second = message(ANNA, "a jednak 1. Gothic", name="anna")
        assert await cog.consider(second) == mod.ALREADY_REWARDED
        assert await xp_of(pool, ANNA) == 600
        assert second.reactions == [] and second.tick_attempts == 0
        assert xp_cog.synced == [{ANNA}]

        # nobody else was touched
        assert await xp_of(pool, BOLEK) == 4990

    run(scenario)


def test_a_person_horus_has_never_seen_gets_a_row():
    async def scenario(pool):
        cog = make_cog(pool)
        assert await cog.consider(message(NEWCOMER, "Tibia", name="nowy")) == mod.GRANTED
        row = await pool.fetchrow("SELECT chtr_name, xp, chatstreak FROM chatters_information_discord WHERE chtr_id = $1", NEWCOMER)
        assert tuple(row) == ("nowy", 500, 0)

    run(scenario)


def test_the_same_message_seen_again_pays_nothing_more():
    async def scenario(pool):
        cog = make_cog(pool)
        seen = message(ANNA, "Tibia")
        assert await cog.consider(seen) == mod.GRANTED
        for _ in range(3):
            assert await cog.consider(seen) == mod.ALREADY_REWARDED
        assert await xp_of(pool, ANNA) == 600
        assert seen.tick_attempts == 1                                     # the tick is there: not sent again

        # the listener gets the message without its reactions; the record keeps it from ticking twice
        seen.reactions.clear()
        assert await cog.consider(seen) == mod.ALREADY_REWARDED
        assert seen.tick_attempts == 1

    run(scenario)


def test_a_restart_does_not_pay_again():
    async def scenario(pool):
        seen = message(ANNA, "Tibia")
        assert await make_cog(pool).consider(seen) == mod.GRANTED

        restarted = make_cog(pool)
        await restarted.cog_load()                                         # CREATE TABLE IF NOT EXISTS: keeps the rows
        assert await restarted.consider(seen) == mod.ALREADY_REWARDED
        assert await restarted.consider(message(ANNA, "Gothic")) == mod.ALREADY_REWARDED
        assert await xp_of(pool, ANNA) == 600

    run(scenario)


def test_two_horuses_at_once_pay_one_person_once():
    async def scenario(pool):
        first, second = make_cog(pool), make_cog(pool)                     # separate locks: only the table decides
        await first.cog_load()
        people = list(range(1000, 1012))
        tasks = []
        for person in people:
            tasks.append(first.consider(message(person, "Tibia")))
            tasks.append(second.consider(message(person, "Gothic")))
        outcomes = await asyncio.gather(*tasks)

        assert sorted(outcomes) == [mod.ALREADY_REWARDED] * len(people) + [mod.GRANTED] * len(people)
        for person in people:
            assert await xp_of(pool, person) == 500
        assert len(await claims(pool)) == len(people)

    run(scenario)


def test_the_table_refuses_a_second_claim_even_when_the_look_up_saw_none():
    """The look-up before a claim is only a shortcut. What makes it once per person is
    the PRIMARY KEY: a claim that loses pays nothing, however the two were timed."""
    async def scenario(pool):
        cog = make_cog(pool)
        await cog.cog_load()

        assert await cog._claim(ANNA, "anna", 10) is True
        assert await cog._claim(ANNA, "anna", 11) is False                 # no look-up in between
        assert await xp_of(pool, ANNA) == 600
        assert await claims(pool) == {ANNA: (mod.EDITION, 10, 500)}

        async def another_horus_pays(person, paid_message_id):
            """Its claim and XP are written but not committed yet."""
            connection = await pool.acquire()
            transaction = connection.transaction()
            await transaction.start()
            await connection.execute(
                "INSERT INTO discord_winter_games_bonus (edition, chtr_id, message_id, xp) VALUES ($1, $2, $3, 500)",
                mod.EDITION, person, paid_message_id,
            )
            await connection.execute("UPDATE chatters_information_discord SET xp = xp + 500 WHERE chtr_id = $1", person)
            return connection, transaction

        # the other Horus commits: ours looked, saw nothing, waited on the row and must not pay
        connection, transaction = await another_horus_pays(BOLEK, 77)
        ours = message(BOLEK, "Gothic")
        waiting = asyncio.ensure_future(cog.consider(ours))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        await transaction.commit()
        await pool.release(connection)
        assert await waiting == mod.ALREADY_REWARDED
        assert await xp_of(pool, BOLEK) == 4990 + 500
        assert ours.reactions == []                                        # paid for message 77, not for this one
        assert (await claims(pool))[BOLEK] == (mod.EDITION, 77, 500)

        # the other Horus fails and rolls back: then ours pays, once
        connection, transaction = await another_horus_pays(CELINA, 88)
        ours = message(CELINA, "Tibia")
        waiting = asyncio.ensure_future(cog.consider(ours))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        await transaction.rollback()
        await pool.release(connection)
        assert await waiting == mod.GRANTED
        assert await xp_of(pool, CELINA) == 500
        assert (await claims(pool))[CELINA] == (mod.EDITION, ours.id, 500)
        assert ticked(ours)

    run(scenario)


def test_a_row_held_by_somebody_else_delays_one_person_not_everybody(monkeypatch):
    """Another session sits on Anna's XP row (an admin tool left open, a transfer in
    progress). Her claim gives up after the lock time-out and is retried by the sweep;
    Bolek's list is paid meanwhile."""
    monkeypatch.setattr(mod, "CLAIM_LOCK_TIMEOUT_MILLISECONDS", 300)

    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        await cog.cog_load()
        anna = message(ANNA, "Tibia", channel=channel)
        bolek = message(BOLEK, "Gothic", channel=channel)

        holder = await pool.acquire()
        transaction = holder.transaction()
        await transaction.start()
        await holder.execute("SELECT 1 FROM chatters_information_discord WHERE chtr_id = $1 FOR UPDATE", ANNA)

        with pytest.raises(asyncpg.exceptions.LockNotAvailableError):
            await asyncio.wait_for(cog.consider(anna), timeout=5)
        assert await claims(pool) == {} and anna.reactions == []

        outcomes = await asyncio.wait_for(cog.sweep(), timeout=5)          # Anna fails again, Bolek is paid
        assert outcomes["failed"] == 1 and outcomes[mod.GRANTED] == 1
        assert await xp_of(pool, BOLEK) == 5490 and ticked(bolek)

        await transaction.rollback()
        await pool.release(holder)
        outcomes = await cog.sweep()
        assert outcomes[mod.GRANTED] == 1
        assert await xp_of(pool, ANNA) == 600 and ticked(anna)

    run(scenario)


def test_discord_being_slow_for_one_message_does_not_hold_up_the_next():
    async def scenario(pool):
        cog = make_cog(pool)
        gate = asyncio.Event()
        slow = message(ANNA, "Tibia", tick_gate=gate)
        fine = message(BOLEK, "Gothic")

        stuck = asyncio.ensure_future(cog.consider(slow))
        await asyncio.sleep(0.2)
        assert not stuck.done() and slow.tick_attempts == 1                # waiting for Discord, XP already saved
        assert await xp_of(pool, ANNA) == 600

        assert await asyncio.wait_for(cog.consider(fine), timeout=5) == mod.GRANTED
        assert ticked(fine)

        gate.set()
        assert await stuck == mod.GRANTED and ticked(slow)

    run(scenario)


def test_the_listener_and_the_sweep_meeting_on_one_message():
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        seen = message(ANNA, "Tibia", channel=channel)
        outcomes = await asyncio.gather(cog.on_message(seen), cog.sweep(), cog.on_message(seen))
        assert await xp_of(pool, ANNA) == 600
        assert ticked(seen)
        assert outcomes[1][mod.GRANTED] + outcomes[1][mod.ALREADY_REWARDED] == 1

    run(scenario)


def test_a_list_posted_while_horus_was_off_is_settled_before_a_later_remark():
    """Messages arrive before on_ready. Without the wait, "kiedy xp?" written right after
    the restart would take the payment and the tick, and the list would get neither."""
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel, swept=False)
        await cog.cog_load()
        the_list = message(ANNA, "1. Tibia\n2. WoW", channel=channel)      # posted while Horus was off
        remark = message(ANNA, "kiedy xp?", channel=channel)               # arrives as Horus connects

        arriving = asyncio.ensure_future(cog.on_message(remark))
        await asyncio.sleep(0.1)
        assert not arriving.done() and await claims(pool) == {}            # waits for the first sweep

        await cog.sweep()
        await arriving
        assert (await claims(pool))[ANNA][1] == the_list.id
        assert ticked(the_list) and remark.reactions == []
        assert await xp_of(pool, ANNA) == 600

    run(scenario)


def test_the_listener_does_not_wait_for_ever_for_the_first_sweep(monkeypatch, caplog):
    monkeypatch.setattr(mod, "FIRST_SWEEP_WAIT_SECONDS", 0.05)

    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel, swept=False)
        seen = message(ANNA, "Tibia", channel=channel)
        with caplog.at_level(logging.WARNING, logger=mod.logger.name):
            await asyncio.wait_for(cog.on_message(seen), timeout=5)
        assert await xp_of(pool, ANNA) == 600 and ticked(seen)

        # and a first sweep that fails still lets the listener through
        broken = make_cog(pool, channel=channel, swept=False)
        channel.history_error = RuntimeError("discord is down")
        with pytest.raises(RuntimeError):
            await broken.sweep()
        assert broken._first_sweep_done.is_set()

    run(scenario)
    assert "the first sweep is not done" in caplog.text


def test_a_tick_that_failed_is_put_back_by_the_sweep_and_the_xp_stays(caplog):
    async def scenario(pool):
        channel = FakeChannel()
        xp_cog = FakeXpCog()
        cog = make_cog(pool, channel=channel, xp_cog=xp_cog)
        seen = message(ANNA, "Tibia", channel=channel, tick_error=discord_error(discord.HTTPException, 503))

        with caplog.at_level(logging.WARNING, logger=mod.logger.name):
            assert await cog.consider(seen) == mod.GRANTED                 # paid although Discord refused the tick
        assert await xp_of(pool, ANNA) == 600
        assert seen.reactions == [] and not await tick_recorded(pool, ANNA)
        assert xp_cog.synced == [{ANNA}]                                   # the rank did not wait for the tick

        seen.tick_error = None                                             # Discord is back
        outcomes = await cog.sweep()
        assert outcomes[mod.TICK_RESTORED] == 1 and outcomes[mod.GRANTED] == 0
        assert ticked(seen) and await tick_recorded(pool, ANNA)
        assert await xp_of(pool, ANNA) == 600

        outcomes = await cog.sweep()                                       # and then leaves it alone
        assert outcomes[mod.TICK_RESTORED] == 0 and seen.tick_attempts == 2

    run(scenario)
    assert "could not tick message" in caplog.text


def test_a_dropped_connection_while_ticking_is_not_an_error_that_escapes():
    """add_reaction can fail below the HTTP layer: that is aiohttp / OSError, not
    discord.HTTPException. The rank must still follow and the sweep must retry."""
    async def scenario(pool):
        channel = FakeChannel()
        xp_cog = FakeXpCog()
        cog = make_cog(pool, channel=channel, xp_cog=xp_cog)
        seen = message(ANNA, "Tibia", channel=channel, tick_error=ConnectionResetError("connection reset"))

        assert await cog.consider(seen) == mod.GRANTED
        assert xp_cog.synced == [{ANNA}]
        assert not await tick_recorded(pool, ANNA)

        seen.tick_error = asyncio.TimeoutError()
        assert (await cog.sweep())[mod.TICK_RESTORED] == 0

        seen.tick_error = None
        assert (await cog.sweep())[mod.TICK_RESTORED] == 1 and ticked(seen)

    run(scenario)


def test_a_tick_a_moderator_took_off_stays_off():
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        seen = message(ANNA, "nie gram w nic", channel=channel)
        assert await cog.consider(seen) == mod.GRANTED and ticked(seen)

        seen.reactions.clear()                                             # the organiser removes Horus's tick
        for _ in range(3):
            outcomes = await cog.sweep()
            assert outcomes[mod.TICK_RESTORED] == 0
        assert seen.reactions == [] and seen.tick_attempts == 1

        # also after a restart
        assert (await make_cog(pool, channel=channel).sweep())[mod.TICK_RESTORED] == 0
        assert seen.reactions == [] and seen.tick_attempts == 1

    run(scenario)


def test_horus_stopped_between_the_xp_and_the_tick():
    async def scenario(pool):
        channel = FakeChannel()
        seen = message(ANNA, "Tibia", channel=channel)

        class Crash(BaseException):
            """Horus killed at this point: nothing after it runs."""

        async def die(emoji):
            raise Crash()

        seen.add_reaction, real_add = die, seen.add_reaction
        with pytest.raises(Crash):
            await make_cog(pool, channel=channel).consider(seen)
        assert await xp_of(pool, ANNA) == 600 and seen.reactions == []

        seen.add_reaction = real_add
        restarted = make_cog(pool, channel=channel, swept=False)
        await restarted.cog_load()
        outcomes = await restarted.sweep()                                 # the start-up sweep
        assert outcomes[mod.TICK_RESTORED] == 1
        assert await xp_of(pool, ANNA) == 600
        assert ticked(seen)

    run(scenario)


def test_a_tick_that_was_added_but_not_recorded_is_not_added_twice():
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        seen = message(ANNA, "Tibia", channel=channel)

        class NoPoolExecute:
            """The pool, except that pool.execute fails - which only _record_tick uses."""

            def __init__(self, pool):
                self._pool = pool

            def __getattr__(self, name):
                return getattr(self._pool, name)

            async def execute(self, *arguments):
                raise OSError("database went away")

        cog.bot.pg_con = NoPoolExecute(pool)
        try:
            assert await cog.consider(seen) == mod.GRANTED                 # never raises
        finally:
            cog.bot.pg_con = pool
        assert ticked(seen) and not await tick_recorded(pool, ANNA)

        outcomes = await cog.sweep()                                       # sees its own tick: records it, adds nothing
        assert outcomes[mod.TICK_RESTORED] == 0
        assert await tick_recorded(pool, ANNA) and seen.tick_attempts == 1

    run(scenario)


def test_a_tick_discord_will_never_take_is_not_tried_again(caplog):
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        gone = message(ANNA, "Tibia", channel=channel, tick_error=discord_error(discord.NotFound, 404))
        blocked = message(BOLEK, "Gothic", channel=channel, tick_error=discord_error(discord.Forbidden, 403))
        with caplog.at_level(logging.INFO, logger=mod.logger.name):
            assert await cog.consider(gone) == mod.GRANTED
            assert await cog.consider(blocked) == mod.GRANTED
            for _ in range(3):
                await cog.sweep()
        assert await xp_of(pool, ANNA) == 600 and await xp_of(pool, BOLEK) == 5490
        assert gone.tick_attempts == 1 and blocked.tick_attempts == 1      # not once per sweep until New Year
        # a later list by the same person is not ticked in its place
        assert await cog.consider(message(ANNA, "Gothic")) == mod.ALREADY_REWARDED

    run(scenario)
    assert caplog.text.count("was deleted before its tick") == 1
    assert caplog.text.count("Discord refuses the tick") == 1


def test_xp_that_cannot_be_saved_leaves_no_claim_behind():
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        await cog.cog_load()
        seen = message(ANNA, "Tibia", channel=channel)

        await pool.execute("ALTER TABLE chatters_information_discord RENAME TO moved_away")
        with pytest.raises(asyncpg.PostgresError):
            await cog.consider(seen)
        assert await claims(pool) == {}                                    # the claim rolled back with the XP
        assert seen.reactions == []                                        # no tick for XP that was not paid

        await cog.on_message(seen)                                         # the listener swallows it ...
        outcomes = await cog.sweep()                                       # ... and so does the sweep
        assert outcomes["failed"] == 1 and await claims(pool) == {}

        await pool.execute("ALTER TABLE moved_away RENAME TO chatters_information_discord")
        outcomes = await cog.sweep()                                       # the database is back: the sweep pays
        assert outcomes[mod.GRANTED] == 1
        assert await xp_of(pool, ANNA) == 600
        assert ticked(seen)

    run(scenario)


def test_the_rank_sync_never_costs_the_reward(caplog):
    async def scenario(pool):
        broken = make_cog(pool, xp_cog=FakeXpCog(error=RuntimeError("discord is down")))
        with caplog.at_level(logging.ERROR, logger=mod.logger.name):
            seen = message(ANNA, "Tibia")
            assert await broken.consider(seen) == mod.GRANTED
        assert await xp_of(pool, ANNA) == 600 and ticked(seen)

        off = FakeXpCog(role_rewards=False)
        assert await make_cog(pool, xp_cog=off).consider(message(BOLEK, "Tibia")) == mod.GRANTED
        assert off.synced == []                                            # role rewards switched off: left alone

        assert await make_cog(pool, xp_cog=None).consider(message(CELINA, "Tibia")) == mod.GRANTED

    run(scenario)
    assert "could not update the XP rank" in caplog.text


def test_the_sweep_pays_what_was_posted_while_horus_was_off():
    async def scenario(pool):
        channel = FakeChannel()
        xp_cog = FakeXpCog()
        cog = make_cog(pool, channel=channel, xp_cog=xp_cog, swept=False)
        await cog.cog_load()

        archive = message(ANNA, "Tibia (rok temu)", channel=channel, message_id=1448012295761428631)
        opening = message(ORGANISER, "Oto rok później. Edycja 2.", channel=channel, message_id=mod.OPENING_MESSAGE_ID)
        anna_1 = message(ANNA, "1. Tibia\n2. WoW", channel=channel)
        ping = message(ORGANISER, "Przypominam! @everyone", channel=channel, mention_everyone=True)
        bolek_picture = message(BOLEK, "", channel=channel)
        celina_remark = message(CELINA, "o, ja też gram w Tibię", channel=channel, reply_to=anna_1)
        anna_2 = message(ANNA, "jeszcze Gothic", channel=channel)
        robot = message(999, "Tibia", channel=channel, bot=True)
        organiser_list = message(ORGANISER, "1. RDR2", channel=channel)
        celina_list = message(CELINA, "1. Heroes 3", channel=channel, reply_to=ping)
        newcomer = message(NEWCOMER, "METIN2", channel=channel, name="nowy")

        outcomes = await cog.sweep()

        assert channel.history_calls == [(None, mod.OPENING_MESSAGE_ID, True)]    # the whole edition, oldest first
        assert outcomes[mod.GRANTED] == 4 and outcomes[mod.ALREADY_REWARDED] == 1
        assert outcomes[mod.REJECTED + "an announcement"] == 1
        assert outcomes[mod.REJECTED + "too short"] == 1
        assert outcomes[mod.REJECTED + "not written by a person"] == 1
        assert outcomes[mod.REJECTED + "a reply to somebody's message"] == 1
        assert [m for m in channel.messages if m.reactions] == [anna_1, organiser_list, celina_list, newcomer]
        assert all(ticked(m) for m in (anna_1, organiser_list, celina_list, newcomer))
        assert (await claims(pool))[ANNA][1] == anna_1.id                   # the FIRST list of each person
        assert (await claims(pool))[CELINA][1] == celina_list.id            # her remark did not use up her bonus
        assert await xp_of(pool, ANNA) == 600 and await xp_of(pool, ORGANISER) == 900500
        assert await xp_of(pool, NEWCOMER) == 500 and await xp_of(pool, BOLEK) == 4990
        assert await xp_of(pool, CELINA) == 500
        assert archive.reactions == [] and opening.reactions == [] and ping.reactions == []
        assert anna_2.reactions == [] and robot.reactions == [] and celina_remark.reactions == []
        assert sorted(xp_cog.synced, key=min) == [{ORGANISER}, {ANNA}, {CELINA}, {NEWCOMER}]

        # Bolek edits his picture post into a list: the next sweep finds it
        bolek_picture.content = "1. Heroes 3"
        outcomes = await cog.sweep()
        assert outcomes[mod.GRANTED] == 1 and outcomes[mod.ALREADY_REWARDED] == 5
        assert await xp_of(pool, BOLEK) == 5490 and ticked(bolek_picture)

        # and a sweep with nothing new changes nothing
        before = {key: await xp_of(pool, key) for key in (ORGANISER, ANNA, BOLEK, CELINA, NEWCOMER)}
        attempts = [m.tick_attempts for m in channel.messages]
        outcomes = await cog.sweep()
        assert outcomes[mod.GRANTED] == 0 and outcomes[mod.TICK_RESTORED] == 0
        assert {key: await xp_of(pool, key) for key in before} == before
        assert [m.tick_attempts for m in channel.messages] == attempts

    run(scenario)


def test_one_message_that_breaks_does_not_stop_the_sweep(caplog):
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel)
        broken = message(ANNA, "Tibia", channel=channel, name="an\x00na")  # PostgreSQL refuses this text
        fine = message(BOLEK, "Gothic", channel=channel)

        with caplog.at_level(logging.WARNING, logger=mod.logger.name):
            outcomes = await cog.sweep()
        assert outcomes["failed"] == 1 and outcomes[mod.GRANTED] == 1
        assert await xp_of(pool, BOLEK) == 5490 and ticked(fine)
        assert await xp_of(pool, ANNA) == 100 and broken.reactions == []

        broken.author.name = "anna"
        assert (await cog.sweep())[mod.GRANTED] == 1
        assert await xp_of(pool, ANNA) == 600 and ticked(broken)

    run(scenario)
    assert "1 message(s) could not be settled" in caplog.text


def test_the_sweep_fetches_a_channel_that_is_not_cached():
    async def scenario(pool):
        channel = FakeChannel()
        cog = make_cog(pool, channel=channel, cached=False)
        message(ANNA, "Tibia", channel=channel)
        assert (await cog.sweep())[mod.GRANTED] == 1
        assert cog.bot.fetched == 1

    run(scenario)


def test_messages_in_other_channels_never_reach_the_database():
    async def scenario(pool):
        cog = make_cog(pool, swept=False)                                  # nor do they wait for the sweep
        cog.bot.pg_con = None                                              # any query would raise
        await asyncio.wait_for(cog.on_message(message(ANNA, "Tibia", channel=FakeChannel(42))), timeout=2)
        assert await cog.consider(message(ANNA, "Tibia", channel=FakeChannel(42))) == mod.REJECTED + "another channel"

    run(scenario)


def test_a_list_written_in_time_is_still_settled_just_after_midnight():
    """Horus (or this PC) was off on New Year's Eve, or the list came in the last second.
    What decides is when the list was WRITTEN; the cog keeps settling for a day."""
    async def scenario(pool):
        channel = FakeChannel()
        in_time = message(ANNA, "Tibia", channel=channel, created_at=mod.EVENT_END - dt.timedelta(hours=5))
        last_second = message(BOLEK, "Gothic", channel=channel, created_at=mod.EVENT_END - dt.timedelta(seconds=1))
        too_late = message(CELINA, "Heroes 3", channel=channel, created_at=mod.EVENT_END + dt.timedelta(seconds=1))

        cog = make_cog(pool, channel=channel, now=mod.EVENT_END + dt.timedelta(minutes=3), swept=False)
        await cog.cog_load()
        await cog.on_ready()                                               # the sweep still starts ...
        assert cog.sweep_loop.is_running()
        await asyncio.sleep(0.2)
        cog.cog_unload()
        await asyncio.sleep(0.05)

        assert await xp_of(pool, ANNA) == 600 and ticked(in_time)          # ... and pays what was written in time
        assert await xp_of(pool, BOLEK) == 5490 and ticked(last_second)
        assert await xp_of(pool, CELINA) == 0 and too_late.reactions == []
        assert await cog.consider(too_late) == mod.REJECTED + "written after the event"

    run(scenario)


def test_after_the_day_of_grace_the_cog_does_nothing():
    async def scenario(pool):
        channel = FakeChannel()
        late = make_cog(pool, channel=channel, now=STOPPED, swept=False)
        await late.cog_load()
        assert not await table_exists(pool)                                # not even its table

        in_time = message(ANNA, "Tibia", channel=channel, created_at=mod.EVENT_END - dt.timedelta(minutes=5))
        assert await late.consider(in_time) == mod.CLOSED
        await asyncio.wait_for(late.on_message(in_time), timeout=2)        # returns at once: no sweep to wait for
        assert dict(await late.sweep()) == {}
        assert channel.history_calls == []
        assert await xp_of(pool, ANNA) == 100 and in_time.reactions == []

        # the loop: on_ready does not start it, and a running one stops itself
        await late.on_ready()
        assert not late.sweep_loop.is_running()
        swept = []

        async def sweep():
            swept.append(1)
            return mod.Counter()

        late.sweep = sweep
        await mod.WinterGamesBonus.sweep_loop.coro(late)
        assert swept == []

    run(scenario)


def test_the_sweep_loop_starts_once_however_many_times_on_ready_arrives():
    async def scenario(pool):
        cog = make_cog(pool)
        swept = []

        async def sweep():
            swept.append(1)
            return mod.Counter()

        cog.sweep = sweep
        for _ in range(5):                                                 # a reconnect, five times over
            await cog.on_ready()
        await asyncio.sleep(0.05)
        assert cog.sweep_loop.is_running()
        assert swept == [1]                                                # one loop, one start-up sweep

        cog.cog_unload()
        await asyncio.sleep(0.05)
        assert not cog.sweep_loop.is_running()

        await cog.on_ready()                                               # a loop that died is started again
        await asyncio.sleep(0.05)
        assert cog.sweep_loop.is_running() and swept == [1, 1]
        cog.cog_unload()
        await asyncio.sleep(0.05)

    run(scenario)


def test_a_sweep_that_fails_does_not_kill_the_loop(caplog):
    async def scenario(pool):
        cog = make_cog(pool)

        async def sweep():
            raise RuntimeError("discord is down")

        cog.sweep = sweep
        with caplog.at_level(logging.ERROR, logger=mod.logger.name):
            await mod.WinterGamesBonus.sweep_loop.coro(cog)                # must not raise: the loop would stop for good

    run(scenario)
    assert "the sweep failed" in caplog.text


def test_a_database_that_is_down_at_start_up_is_tried_again(caplog):
    async def scenario(pool):
        cog = make_cog(pool)
        working = cog.bot.pg_con

        class Down:
            def acquire(self):
                raise OSError("database is down")

        cog.bot.pg_con = Down()
        with caplog.at_level(logging.INFO, logger=mod.logger.name):
            await cog.cog_load()                                           # never raises
            assert await cog.consider(message(ANNA, "Tibia")) == mod.NO_TABLE
            assert caplog.text.count("Could not create the table") == 1    # said once, not at every message

            cog.bot.pg_con = working
            assert await cog.consider(message(ANNA, "Tibia")) == mod.GRANTED
        assert "is ready now" in caplog.text
        assert await xp_of(pool, ANNA) == 600

    run(scenario)
