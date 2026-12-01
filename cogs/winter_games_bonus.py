# -*- coding: utf-8 -*-
"""
Zimowe klimacenie, edition 2 (December 2026): 500 XP for a list of games.

The organiser's rule for the channel: everyone posts ONE message with up to
five titles they are going to play, or keep coming back to, over Christmas.
Horus pays BONUS_XP for it, once per person, and puts a green tick on the
message that counted, so its author can see it was accepted.

What counts as a list (`rejection_reason`):
- written in the channel after the organiser's opening posts of this edition
  (everything older is last year's lists, kept as an archive) and before
  EVENT_END, by Discord's own time stamp;
- by a person - not a bot, not a webhook - as an ordinary message;
- at least MIN_WRITTEN_CHARACTERS letters and digits long - as long as the
  shortest list of last year's edition - so "xd", an emoji, a link or a
  picture alone is not a list;
- not an announcement: a message that really pings @everyone / @here or a
  role is the organiser speaking;
- not a comment: a reply to somebody else's message is a remark about their
  list. A reply to the organiser's opening post or announcement is a list.
Horus cannot tell a game title from any other word, so it does not count the
titles ("at most five" stays the organiser's to enforce), and the FIRST
message of a person that passes the rules above is the one that is paid.

Once per person: the claim is a row in discord_winter_games_bonus, written in
the same transaction as the XP. Its PRIMARY KEY (edition, chtr_id) is what
keeps a second message, a restart or a second Horus from paying twice. The
tick is added after the commit and recorded in ticked_at; a tick that could
not be added (Discord down, Horus stopped in between) is put back by the next
sweep. Once recorded it is never added again, so a tick a moderator takes off
stays off.

The sweep (at start-up and every SWEEP_MINUTES) reads the channel since the
opening posts, oldest first, and treats every message like a new one. It is
what catches lists posted while Horus was off, a message edited into a list,
and anything the database refused when it arrived. The listener waits for
the first sweep, so a list posted while Horus was off is settled before a
later remark by the same person.

The XP is flat - no streak or guild-tag multiplier - and comes on top of the
ordinary message XP (cogs/discord_xp.py). One side effect there: that cog
counts every reaction on a message towards its "reaction_threshold" bonus,
Horus's tick included, so a ticked list needs one reaction fewer.

The end: a list must be written before EVENT_END (New Year in Poland). The
cog keeps settling such lists for SETTLE_GRACE longer - Horus may have been
off at midnight - and after that the listener and the sweep do nothing. This
file can be deleted then; the table may stay (it is keyed by edition, so a
later edition can use it again).

Taking a bonus back by hand (there is no command for it): delete the message
on Discord first - otherwise the next sweep pays it again - then
    DELETE FROM discord_winter_games_bonus
        WHERE edition = '2026' AND chtr_id = <discord id>;
    UPDATE chatters_information_discord
        SET xp = GREATEST(xp - 500, 0) WHERE chtr_id = <discord id>;
The person's next list then counts.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
from collections import Counter
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

logger = logging.getLogger(__name__)

# ❄️│zimowe-klimacenie
CHANNEL_ID = 1448009813085655080

# One claim per person per edition.
EDITION = "2026"

BONUS_XP = 500

# The green tick.
APPROVED_EMOJI = "\N{WHITE HEAVY CHECK MARK}"

# The organiser's second opening post of this edition (2026-12-01). Messages
# up to and including it are the announcement and last year's archive.
OPENING_MESSAGE_ID = 1577252083793666070

# A list must be written before this: New Year in Poland.
EVENT_END = dt.datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Warsaw"))

# How much longer lists written in time are still settled (Horus off at
# midnight, a list sent in the last second). After it the cog does nothing.
SETTLE_GRACE = dt.timedelta(days=1)
SETTLE_UNTIL = EVENT_END + SETTLE_GRACE

SWEEP_MINUTES = 15

# How long a message that has just arrived waits for the first sweep of this
# process before it is settled anyway.
FIRST_SWEEP_WAIT_SECONDS = 600

# How long a claim waits for a row another session holds before it gives up
# until the next sweep (the XP transfers in discord_xp.py do the same).
CLAIM_LOCK_TIMEOUT_MILLISECONDS = 5000

# The shortest message that counts, in letters and digits (emoji, mentions
# and links aside). Taken from the 42 lists of the 2025 edition: the shortest
# was "Tibia ❤️" (5), then "METIN2" (6), then nothing under 15; the median
# was 74. So 5 refuses none of them and turns away "xd", "ok", "lol", "+1".
MIN_WRITTEN_CHARACTERS = 5

SUBMISSION_TYPES = (
    discord.MessageType.default,
    discord.MessageType.reply,
)

# What `consider` answers.
GRANTED = "granted"
ALREADY_REWARDED = "already rewarded"
TICK_RESTORED = "tick restored"
CLOSED = "the cog has stopped"
NO_TABLE = "no table"
REJECTED = "rejected: "

# What `_tick` answers.
TICK_ADDED = "added"
TICK_LATER = "later"
TICK_NEVER = "never"

# A claim as the cog carries it: (the paid message, whether its tick is
# settled - added, or refused by Discord for good).
Claim = Tuple[int, bool]

# Parts of a message that are not something its author wrote out: custom
# emoji, mentions of people / roles / channels, timestamps and links.
_NOT_WRITTEN = re.compile(
    r"<a?:\w+:\d+>"
    r"|<[@#][!&]?\d+>"
    r"|<t:-?\d+(?::[a-zA-Z])?>"
    r"|https?://\S+"
)


def written_characters(content: Optional[str]) -> int:
    """How many letters and digits the author typed, markup and links aside."""
    text = _NOT_WRITTEN.sub(" ", content or "")
    return sum(1 for character in text if character.isalnum())


def is_announcement(message) -> bool:
    """
    Whether the message really pinged @everyone / @here or a role.

    Both are Discord's answer, not the text: somebody without the permission
    who types @everyone or names a role pings nobody and announces nothing.
    """
    return bool(message.mention_everyone or message.role_mentions)


def comments_on_somebody(message) -> bool:
    """
    Whether the message is a reply to another person's list.

    A reply to the organiser's opening posts or to an announcement is how
    people hand in a list, and a reply to one's own message adds to it. When
    Discord does not say what was replied to (the message is gone), the
    reply gets the benefit of the doubt.
    """
    if message.type != discord.MessageType.reply:
        return False

    reference = getattr(message, "reference", None)
    target = getattr(reference, "resolved", None)
    target_author = getattr(target, "author", None)

    if target_author is None:
        # None, or a DeletedReferencedMessage: nothing to judge by.
        return False

    if target_author.id == message.author.id:
        return False

    if target.id <= OPENING_MESSAGE_ID:
        return False

    return not is_announcement(target)


def rejection_reason(message) -> Optional[str]:
    """
    Why this message is not a list of games for this edition; None when it is.

    Looks at the message alone - whether its author was already paid is the
    database's answer, not this function's.
    """
    if message.channel.id != CHANNEL_ID:
        return "another channel"

    if message.id <= OPENING_MESSAGE_ID:
        return "older than this edition"

    # Discord's own clock, so a list stamped after midnight never counts,
    # whatever this PC's clock says.
    if message.created_at >= EVENT_END:
        return "written after the event"

    if message.author.bot or message.webhook_id is not None:
        return "not written by a person"

    if message.type not in SUBMISSION_TYPES:
        return "not an ordinary message"

    if is_announcement(message):
        return "an announcement"

    if comments_on_somebody(message):
        return "a reply to somebody's message"

    if written_characters(message.content) < MIN_WRITTEN_CHARACTERS:
        return "too short"

    return None


def has_own_tick(message) -> bool:
    """Whether Horus's tick is already on the message (as far as it shows)."""
    return any(
        reaction.me and str(reaction.emoji) == APPROVED_EMOJI
        for reaction in message.reactions
    )


class WinterGamesBonus(commands.Cog, name="winter_games_bonus"):
    def __init__(self, bot):
        self.bot = bot

        # One claim is decided at a time: the listener and the sweep can
        # meet on the same message. Held for the database only, never while
        # Discord is being talked to.
        self._lock = asyncio.Lock()

        # Set when the first sweep of this process is over (however it went).
        self._first_sweep_done = asyncio.Event()

        self._table_ready = False
        self._table_failure_logged = False

    # ---------- the clock ----------

    def _now(self) -> dt.datetime:
        return discord.utils.utcnow()

    def is_active(self) -> bool:
        """
        Whether the cog still does anything. Lists written before EVENT_END
        are settled until SETTLE_UNTIL; after that nothing here acts.
        """
        return self._now() < SETTLE_UNTIL

    # ---------- life cycle ----------

    async def cog_load(self) -> None:
        """Never raises: a missing table is created again before a claim."""
        if not self.is_active():
            logger.info(
                "Zimowe klimacenie %s is over. The bonus cog stays idle "
                "and can be removed.",
                EDITION,
            )
            return

        await self._ensure_table()

    def cog_unload(self) -> None:
        self.sweep_loop.cancel()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # on_ready arrives again after every reconnect: start the sweep once,
        # and start it again only if it died.
        if not self.is_active() or self.sweep_loop.is_running():
            return

        self.sweep_loop.start()
        logger.info(
            "Zimowe klimacenie %s: %s XP per list in channel %s, lists "
            "written before %s. Sweep every %s minutes.",
            EDITION,
            BONUS_XP,
            CHANNEL_ID,
            EVENT_END.isoformat(),
            SWEEP_MINUTES,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.channel.id != CHANNEL_ID or not self.is_active():
            return

        # Messages arrive before on_ready does. A list posted while Horus was
        # off has to be settled first, or a later remark by the same person
        # would take the payment and the tick.
        if not self._first_sweep_done.is_set():
            try:
                await asyncio.wait_for(
                    self._first_sweep_done.wait(),
                    FIRST_SWEEP_WAIT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Zimowe klimacenie: the first sweep is not done after "
                    "%s seconds; settling message %s without it.",
                    FIRST_SWEEP_WAIT_SECONDS,
                    message.id,
                )

        try:
            await self.consider(message)
        except Exception:
            # The sweep comes back to this message.
            logger.exception(
                "Zimowe klimacenie: could not settle message %s; "
                "the next sweep tries again.",
                message.id,
            )

    # ---------- the sweep ----------

    @tasks.loop(minutes=SWEEP_MINUTES)
    async def sweep_loop(self) -> None:
        if not self.is_active():
            logger.info(
                "Zimowe klimacenie %s is over. The sweep stops.",
                EDITION,
            )
            self.sweep_loop.stop()
            return

        try:
            outcomes = await self.sweep()
        except Exception:
            logger.exception("Zimowe klimacenie: the sweep failed.")
            return

        if outcomes[GRANTED] or outcomes[TICK_RESTORED]:
            logger.info(
                "Zimowe klimacenie sweep: %s paid, %s ticks restored.",
                outcomes[GRANTED],
                outcomes[TICK_RESTORED],
            )

    @sweep_loop.before_loop
    async def _before_sweep_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def sweep(self) -> Counter:
        """
        Read the channel since the opening posts, oldest first, and settle
        every message as if it had just arrived.

        Returns how many messages met each outcome. One message that cannot
        be settled does not stop the ones after it.
        """
        try:
            return await self._sweep()
        finally:
            # Whatever happened, the listener must not wait for ever.
            self._first_sweep_done.set()

    async def _sweep(self) -> Counter:
        outcomes: Counter = Counter()

        if not self.is_active():
            return outcomes

        channel = self.bot.get_channel(CHANNEL_ID)

        if channel is None:
            channel = await self.bot.fetch_channel(CHANNEL_ID)

        if not await self._ensure_table():
            return outcomes

        # One query instead of one per message.
        known_claims = await self._all_claims()
        failures = 0

        async for message in channel.history(
            limit=None,
            after=discord.Object(id=OPENING_MESSAGE_ID),
            oldest_first=True,
        ):
            try:
                outcome = await self.consider(message, known_claims)
            except Exception:
                failures += 1

                if failures == 1:
                    logger.exception(
                        "Zimowe klimacenie: could not settle message %s "
                        "during the sweep.",
                        message.id,
                    )
                continue

            outcomes[outcome] += 1

        if failures:
            logger.warning(
                "Zimowe klimacenie: %s message(s) could not be settled in "
                "this sweep; the next one tries again.",
                failures,
            )
            outcomes["failed"] = failures

        return outcomes

    # ---------- one message ----------

    async def consider(
        self,
        message,
        known_claims: Optional[Dict[int, Claim]] = None,
    ) -> str:
        """
        Pay the author for this message if it is their first list, tick it,
        and say what happened.

        Safe to call any number of times for the same message.

        known_claims ({author id: claim}) saves the look-up when the caller
        has just read the whole table; it is kept up to date.
        """
        if not self.is_active():
            return CLOSED

        reason = rejection_reason(message)

        if reason is not None:
            return REJECTED + reason

        author = message.author

        async with self._lock:
            if not await self._ensure_table():
                return NO_TABLE

            granted, claim = await self._decide(message, known_claims)

        # From here on the database has the truth and Discord may take its
        # time: nothing below can pay twice, and nobody else waits for it.
        if granted:
            logger.info(
                "Zimowe klimacenie: %s XP to %s (%s) for message %s.",
                BONUS_XP,
                author.name,
                author.id,
                message.id,
            )
            await self._sync_rank(author.id)

        if claim is None:
            return ALREADY_REWARDED

        paid_message_id, tick_settled = claim

        if paid_message_id != message.id or tick_settled:
            return ALREADY_REWARDED

        # The XP was paid for this very message and its tick is not settled
        # yet: just paid, or the tick failed last time, or Horus stopped
        # between the two.
        if has_own_tick(message):
            tick = TICK_ADDED
            restored = False
        else:
            tick = await self._tick(message)
            restored = tick == TICK_ADDED and not granted

        if tick != TICK_LATER:
            if await self._record_tick(author.id, message.id):
                if known_claims is not None:
                    known_claims[author.id] = (message.id, True)

        if granted:
            return GRANTED

        return TICK_RESTORED if restored else ALREADY_REWARDED

    async def _decide(
        self,
        message,
        known_claims: Optional[Dict[int, Claim]],
    ) -> Tuple[bool, Optional[Claim]]:
        """
        (whether this call paid, the author's claim as it stands now).

        The only part that runs under the lock: the look-up and the claim.
        """
        author = message.author

        if known_claims is not None:
            claim = known_claims.get(author.id)
        else:
            claim = await self._claim_of(author.id)

        if claim is not None:
            return False, claim

        if await self._claim(author.id, author.name, message.id):
            claim = (message.id, False)

            if known_claims is not None:
                known_claims[author.id] = claim

            return True, claim

        # Paid a moment ago for some message (another Horus runs, or the
        # table was read before the listener paid): find out which one.
        claim = await self._claim_of(author.id)

        if known_claims is not None and claim is not None:
            known_claims[author.id] = claim

        return False, claim

    async def _tick(self, message) -> str:
        """
        Put the tick on the message. Never raises; the XP is already paid.

        TICK_ADDED, TICK_LATER (the next sweep tries again) or TICK_NEVER
        (Discord will not have it: the message is gone, or it refuses the
        reaction for good).
        """
        try:
            await message.add_reaction(APPROVED_EMOJI)
            return TICK_ADDED

        except discord.NotFound:
            logger.info(
                "Zimowe klimacenie: message %s was deleted before its tick.",
                message.id,
            )
            return TICK_NEVER

        except discord.Forbidden as error:
            # The permission is missing in the channel, the author blocked
            # Horus, or the message carries as many reactions as it can.
            logger.warning(
                "Zimowe klimacenie: Discord refuses the tick on message %s "
                "(%s). The XP is paid; the tick is not tried again.",
                message.id,
                error,
            )
            return TICK_NEVER

        except Exception as error:
            # Not only discord.HTTPException: a dropped connection or a
            # time-out comes from aiohttp / the operating system.
            logger.warning(
                "Zimowe klimacenie: could not tick message %s (%s: %s); "
                "the next sweep tries again.",
                message.id,
                type(error).__name__,
                error,
            )
            return TICK_LATER

    async def _sync_rank(self, discord_id: int) -> None:
        """
        Let the XP cog move the member to the rank the new total deserves
        (and announce it). Never raises: the XP is already saved.
        """
        xp_cog = self.bot.get_cog("discord_xp")

        if xp_cog is None:
            return

        try:
            if not xp_cog.config.get("role_rewards_enabled"):
                return

            await xp_cog._update_roles_for_users({discord_id})

        except Exception:
            logger.exception(
                "Zimowe klimacenie: could not update the XP rank of "
                "user %s after the bonus.",
                discord_id,
            )

    # ---------- the database ----------

    async def _ensure_table(self) -> bool:
        """
        Create discord_winter_games_bonus when it does not exist yet.

        Idempotent. On failure it returns False and logs once; it is tried
        again before the next claim, so a database that was down at start-up
        does not switch the bonus off until a restart.
        """
        if self._table_ready:
            return True

        try:
            async with self.bot.pg_con.acquire() as connection:
                await connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS discord_winter_games_bonus (
                        edition TEXT NOT NULL,
                        chtr_id BIGINT NOT NULL,
                        message_id BIGINT NOT NULL,
                        xp BIGINT NOT NULL,
                        granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        ticked_at TIMESTAMPTZ,
                        PRIMARY KEY (edition, chtr_id)
                    )
                    """
                )

        except Exception:
            if not self._table_failure_logged:
                self._table_failure_logged = True
                logger.exception(
                    "Could not create the table discord_winter_games_bonus. "
                    "No winter bonus is paid until it exists; the sweep "
                    "pays the waiting lists once it does."
                )
            return False

        if self._table_failure_logged:
            logger.info(
                "The table discord_winter_games_bonus is ready now."
            )

        self._table_ready = True
        self._table_failure_logged = False
        return True

    async def _all_claims(self) -> Dict[int, Claim]:
        """{author id: claim} for this edition."""
        rows = await self.bot.pg_con.fetch(
            """
            SELECT
                chtr_id,
                message_id,
                ticked_at IS NOT NULL AS tick_settled
            FROM discord_winter_games_bonus
            WHERE edition = $1
            """,
            EDITION,
        )

        return {
            int(row["chtr_id"]): (
                int(row["message_id"]),
                bool(row["tick_settled"]),
            )
            for row in rows
        }

    async def _claim_of(self, discord_id: int) -> Optional[Claim]:
        """This person's claim, or None."""
        row = await self.bot.pg_con.fetchrow(
            """
            SELECT
                message_id,
                ticked_at IS NOT NULL AS tick_settled
            FROM discord_winter_games_bonus
            WHERE edition = $1
                AND chtr_id = $2
            """,
            EDITION,
            discord_id,
        )

        if row is None:
            return None

        return int(row["message_id"]), bool(row["tick_settled"])

    async def _claim(
        self,
        discord_id: int,
        username: str,
        message_id: int,
    ) -> bool:
        """
        Record the claim and add the XP in ONE transaction.

        True when this call paid. False when the person already has a claim
        for this edition - then nothing is written. An error leaves neither
        the claim nor the XP behind.
        """
        async with self.bot.pg_con.acquire() as connection:
            async with connection.transaction():
                # LOCAL: only this transaction. A row somebody else holds
                # for too long raises LockNotAvailableError: the claim rolls
                # back and the next sweep tries again, instead of everybody
                # else's list waiting behind this one.
                await connection.execute(
                    "SET LOCAL lock_timeout = "
                    f"{int(CLAIM_LOCK_TIMEOUT_MILLISECONDS)}"
                )

                claimed = await connection.fetchval(
                    """
                    INSERT INTO discord_winter_games_bonus (
                        edition,
                        chtr_id,
                        message_id,
                        xp
                    )
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (edition, chtr_id)
                    DO NOTHING
                    RETURNING chtr_id
                    """,
                    EDITION,
                    discord_id,
                    message_id,
                    BONUS_XP,
                )

                if claimed is None:
                    return False

                await connection.execute(
                    """
                    INSERT INTO chatters_information_discord (
                        chtr_id,
                        chtr_name,
                        xp,
                        chatstreak
                    )
                    VALUES ($1, $2, $3, 0)
                    ON CONFLICT (chtr_id)
                    DO UPDATE SET
                        chtr_name = EXCLUDED.chtr_name,
                        xp = (
                            chatters_information_discord.xp
                            + EXCLUDED.xp
                        )
                    """,
                    discord_id,
                    username,
                    BONUS_XP,
                )

        return True

    async def _record_tick(self, discord_id: int, message_id: int) -> bool:
        """
        Remember that the tick of this claim is settled, so no sweep adds it
        again. Never raises: if it cannot be written now, the next sweep
        sees the tick on the message and writes it then.
        """
        try:
            await self.bot.pg_con.execute(
                """
                UPDATE discord_winter_games_bonus
                SET ticked_at = now()
                WHERE edition = $1
                    AND chtr_id = $2
                    AND message_id = $3
                    AND ticked_at IS NULL
                """,
                EDITION,
                discord_id,
                message_id,
            )
            return True

        except Exception as error:
            logger.warning(
                "Zimowe klimacenie: could not record the tick of message "
                "%s (%s: %s); the next sweep does.",
                message_id,
                type(error).__name__,
                error,
            )
            return False


async def setup(bot):
    await bot.add_cog(WinterGamesBonus(bot))
