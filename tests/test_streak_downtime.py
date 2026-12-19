# -*- coding: utf-8 -*-
"""Chat streaks and Horus's own downtime (cogs/discord_xp.py).

From 2026-12-14 16:10 to 2026-12-17 10:17 (Warsaw) Horus was off, and everybody who
wrote on the 14th and came back on the 17th started again from 1. Now a day on which
Horus was off for at least an hour does not break a streak: the streak goes on by one,
as if that day had not been there.

The rules are plain functions, tested first without a database. The rest runs against
a real PostgreSQL server, like tests/test_xp_transfers.py, and is skipped when none
answers: HORUS_TEST_DATABASE_URL, default the throw-away server on port 55432.
NEVER point it at a production server.

Run from the repo root: python -m pytest tests/test_streak_downtime.py
"""

import asyncio
import datetime as dt
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asyncpg  # noqa: E402

from cogs import discord_xp  # noqa: E402

W = discord_xp.WARSAW_TIMEZONE
D = dt.date


def at(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=W)


# The real outage.
OUTAGE = (at(14, 16, 10), at(17, 10, 17))


# ---------- which days are excused ----------

def test_the_december_outage_excuses_the_14th_to_the_17th():
    assert discord_xp.excused_days([OUTAGE], D(2026, 12, 13), D(2026, 12, 18)) == {
        D(2026, 12, 14), D(2026, 12, 15), D(2026, 12, 16), D(2026, 12, 17)}


def test_a_restart_excuses_nothing():
    restarts = [(at(18, 9, 0), at(18, 9, 2)), (at(18, 15, 0), at(18, 15, 3))]
    assert discord_xp.excused_days(restarts, D(2026, 12, 18), D(2026, 12, 18)) == set()


def test_short_downtimes_of_one_day_add_up():
    halves = [(at(18, 1, 0), at(18, 1, 30)), (at(18, 20, 0), at(18, 20, 30))]
    assert discord_xp.excused_days(halves, D(2026, 12, 18), D(2026, 12, 18)) == {D(2026, 12, 18)}


def test_the_day_is_cut_at_midnight_in_warsaw():
    # 23:30 to 00:40: 30 minutes on one day, 40 on the next - neither is excused.
    assert discord_xp.excused_days([(at(18, 23, 30), at(19, 0, 40))],
                                   D(2026, 12, 18), D(2026, 12, 19)) == set()


def test_times_from_the_database_are_utc():
    utc = dt.timezone.utc
    outage = (OUTAGE[0].astimezone(utc), OUTAGE[1].astimezone(utc))
    assert discord_xp.excused_days([outage], D(2026, 12, 14), D(2026, 12, 17)) == {
        D(2026, 12, 14), D(2026, 12, 15), D(2026, 12, 16), D(2026, 12, 17)}


# ---------- does the streak go on ----------

EXCUSED = {D(2026, 12, 14), D(2026, 12, 15), D(2026, 12, 16), D(2026, 12, 17)}


@pytest.mark.parametrize("last, today, goes_on", [
    (D(2026, 12, 18), D(2026, 12, 19), True),    # yesterday: as always
    (D(2026, 12, 17), D(2026, 12, 19), False),   # missed the 18th, Horus was there
    (D(2026, 12, 14), D(2026, 12, 18), True),    # wrote on the 14th, back on the 18th
    (D(2026, 12, 13), D(2026, 12, 17), True),    # the 14th is excused too
    (D(2026, 12, 12), D(2026, 12, 17), False),   # the 13th was missed
    (D(2026, 12, 14), D(2026, 12, 19), False),   # ... and then the 18th
])
def test_streak_goes_on(last, today, goes_on):
    assert discord_xp.streak_goes_on(last, today, EXCUSED) is goes_on


def test_without_downtime_it_is_the_old_rule():
    assert discord_xp.streak_goes_on(D(2026, 12, 1), D(2026, 12, 2), set())
    assert not discord_xp.streak_goes_on(D(2026, 12, 1), D(2026, 12, 3), set())


# ---------- with the database ----------

SERVER = os.environ.get(
    "HORUS_TEST_DATABASE_URL",
    "postgresql://tester@127.0.0.1:55432",
).rstrip("/")
DATABASE = f"horus_streak_test_{os.getpid()}"


class FakeBot:
    def __init__(self, pool):
        self.pg_con = pool


def make_cog(pool, today):
    cog = discord_xp.DiscordXP.__new__(discord_xp.DiscordXP)
    cog.bot = FakeBot(pool)
    cog.config = {"external_xp_enabled": False}
    cog.streak_cache = {}
    cog.streak_lock = asyncio.Lock()
    cog.milestones = []
    cog._today = lambda: today

    async def milestone(username, streak):
        cog.milestones.append((username, streak))

    cog._send_streak_milestone_notification = milestone
    return cog


async def _with_database(scenario):
    try:
        admin = await asyncpg.connect(f"{SERVER}/postgres", timeout=5)
    except Exception:  # noqa: BLE001 - no test server here
        pytest.skip("PostgreSQL test server is not reachable (see the module docstring).")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{DATABASE}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{DATABASE}"')
        pool = await asyncpg.create_pool(f"{SERVER}/{DATABASE}", min_size=1, max_size=4)
        try:
            await pool.execute(
                """
                CREATE TABLE chatters_information_discord (
                    chtr_id BIGINT PRIMARY KEY,
                    chtr_name TEXT,
                    xp BIGINT NOT NULL DEFAULT 0,
                    chatstreak INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE discord_chat_activity (
                    chtr_id BIGINT PRIMARY KEY,
                    last_active_date DATE NOT NULL
                );
                """
            )
            return await scenario(pool)
        finally:
            await pool.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{DATABASE}" WITH (FORCE)')
        await admin.close()


def run(scenario):
    return asyncio.run(_with_database(scenario))


async def given(pool, user, streak, last_active):
    await pool.execute(
        "INSERT INTO chatters_information_discord VALUES ($1, 'u', 0, $2)", user, streak)
    await pool.execute("INSERT INTO discord_chat_activity VALUES ($1, $2)", user, last_active)


async def stored_streak(pool, user):
    return await pool.fetchval(
        "SELECT chatstreak FROM chatters_information_discord WHERE chtr_id = $1", user)


def test_a_downtime_is_written_down_at_start_up():
    async def scenario(pool):
        cog = make_cog(pool, D(2026, 12, 19))
        await cog._record_downtime()                     # first start: nothing to compare with
        assert await pool.fetchval("SELECT count(*) FROM horus_downtime") == 0

        await pool.execute("UPDATE horus_heartbeat SET last_seen = now() - interval '3 hours'")
        await cog._record_downtime()
        started, ended = await pool.fetchrow("SELECT started_at, ended_at FROM horus_downtime")
        assert dt.timedelta(hours=2, minutes=59) < ended - started < dt.timedelta(hours=3, minutes=1)

        await pool.execute("UPDATE horus_heartbeat SET last_seen = now() - interval '1 minute'")
        await cog._record_downtime()                     # a quick restart
        assert await pool.fetchval("SELECT count(*) FROM horus_downtime") == 1

    run(scenario)


def test_the_streak_goes_on_after_the_outage():
    async def scenario(pool):
        await make_cog(pool, D(2026, 12, 13))._record_downtime()
        await pool.execute("INSERT INTO horus_downtime VALUES ($1, $2)", *OUTAGE)
        await given(pool, 1, 150, D(2026, 12, 14))
        await given(pool, 2, 9, D(2026, 12, 14))
        await given(pool, 3, 40, D(2026, 12, 12))

        cog = make_cog(pool, D(2026, 12, 18))
        assert await cog._get_or_update_chatstreak(1, "kula") == 151
        assert await cog._get_or_update_chatstreak(2, "dziewiec") == 10
        assert await cog._get_or_update_chatstreak(3, "dawno") == 1
        assert await stored_streak(pool, 1) == 151
        # the milestone is announced as before
        assert cog.milestones == [("dziewiec", 10)]

    run(scenario)


def test_the_streak_is_shown_while_it_still_holds():
    async def scenario(pool):
        await make_cog(pool, D(2026, 12, 13))._record_downtime()
        await pool.execute("INSERT INTO horus_downtime VALUES ($1, $2)", *OUTAGE)

        on_the_17th = make_cog(pool, D(2026, 12, 17))
        assert await on_the_17th._shown_streak(150, D(2026, 12, 14)) == 150
        assert await on_the_17th._shown_streak(40, D(2026, 12, 12)) == 0

        on_the_19th = make_cog(pool, D(2026, 12, 19))
        assert await on_the_19th._shown_streak(150, D(2026, 12, 14)) == 0
        assert await on_the_19th._shown_streak(3, D(2026, 12, 18)) == 3

    run(scenario)


def test_without_the_downtime_table_the_old_rule_holds():
    async def scenario(pool):
        await given(pool, 1, 150, D(2026, 12, 14))
        cog = make_cog(pool, D(2026, 12, 18))
        assert await cog._get_or_update_chatstreak(1, "kula") == 1
        assert await cog._shown_streak(150, D(2026, 12, 14)) == 0

    run(scenario)
