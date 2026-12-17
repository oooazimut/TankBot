"""Политика SMS: событие, не чаще раза в 6 часов, не более 10 SMS."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from service.alarm_state import classify_level

logger = logging.getLogger(__name__)

SMS_INTERVAL = timedelta(hours=6)
RETRY_INTERVAL = timedelta(minutes=10)
MAX_SMS_PER_EVENT = 10
DAILY_LIMIT = 1
MSK = ZoneInfo("Europe/Moscow")

EVENT_KEYS = (
    "sensor_failure",
    "second_crit",
    "lack_of_power",
    "accident_1",
    "accident_2",
    "accident_3",
)

LEVEL_EVENTS = {
    "failure": "sensor_failure",
    "critical": "second_crit",
    "lack_of_power": "lack_of_power",
}

TEXTS = {
    "sensor_failure": "ТАНК: авария датчика уровня {level:.1f}",
    "second_crit": "ТАНК: 2-й крит. уровень {level:.1f}",
    "lack_of_power": "ТАНК: насос не включился, уровень {level:.1f}",
    "accident_1": "ТАНК: превышение тока насоса",
    "accident_2": "ТАНК: неисправен насос/засор",
    "accident_3": "ТАНК: превышение тока + неисправен насос",
}

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS sms_events (
  event_key TEXT PRIMARY KEY,
  active INTEGER NOT NULL DEFAULT 0,
  last_sms_at TEXT,
  count INTEGER NOT NULL DEFAULT 0,
  last_attempt_at TEXT,
  last_error TEXT
)
"""

UPSERT_SQL = """
INSERT INTO sms_events
  (event_key, active, last_sms_at, count, last_attempt_at, last_error)
VALUES
  (:event_key, :active, :last_sms_at, :count, :last_attempt_at, :last_error)
ON CONFLICT(event_key) DO UPDATE SET
  active = excluded.active,
  last_sms_at = excluded.last_sms_at,
  count = excluded.count,
  last_attempt_at = excluded.last_attempt_at,
  last_error = excluded.last_error
"""

CREATE_DAILY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS sms_daily (
  day TEXT PRIMARY KEY,
  count INTEGER NOT NULL DEFAULT 0
)
"""

UPSERT_DAILY_SQL = """
INSERT INTO sms_daily (day, count) VALUES (:day, :count)
ON CONFLICT(day) DO UPDATE SET count = excluded.count
"""

Sender = Callable[[str], Awaitable[str | None]]


@dataclass
class EventState:
    active: bool = False
    last_sms_at: datetime | None = None
    count: int = 0
    last_attempt_at: datetime | None = None
    last_error: str | None = None


def active_events(level: float, accidents: int) -> set[str]:
    events = set()
    event_key = LEVEL_EVENTS.get(classify_level(level))
    if event_key:
        events.add(event_key)
    if accidents in (1, 2, 3):
        events.add(f"accident_{accidents}")
    return events


def render_text(event_key: str, level: float) -> str:
    return TEXTS[event_key].format(level=level)


def _should_send(state: EventState, now: datetime) -> bool:
    if state.count >= MAX_SMS_PER_EVENT:
        return False
    if state.last_attempt_at and now - state.last_attempt_at < RETRY_INTERVAL:
        return False
    if state.last_sms_at and now - state.last_sms_at < SMS_INTERVAL:
        return False
    return True


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


async def _load_states(session: AsyncSession) -> dict[str, EventState]:
    result = await session.execute(
        text(
            "SELECT event_key, active, last_sms_at, count, "
            "last_attempt_at, last_error FROM sms_events"
        )
    )
    return {
        row.event_key: EventState(
            active=bool(row.active),
            last_sms_at=_parse_dt(row.last_sms_at),
            count=row.count,
            last_attempt_at=_parse_dt(row.last_attempt_at),
            last_error=row.last_error,
        )
        for row in result
    }


async def _save_states(session: AsyncSession, states: dict[str, EventState]) -> None:
    for event_key, state in states.items():
        await session.execute(
            text(UPSERT_SQL),
            {
                "event_key": event_key,
                "active": 1 if state.active else 0,
                "last_sms_at": (
                    state.last_sms_at.isoformat() if state.last_sms_at else None
                ),
                "count": state.count,
                "last_attempt_at": (
                    state.last_attempt_at.isoformat() if state.last_attempt_at else None
                ),
                "last_error": state.last_error,
            },
        )


def _day_key(now: datetime) -> str:
    return now.astimezone(MSK).date().isoformat()


async def _load_daily_count(session: AsyncSession, day: str) -> int:
    result = await session.execute(
        text("SELECT count FROM sms_daily WHERE day = :day"), {"day": day}
    )
    value = result.scalar_one_or_none()
    return int(value or 0)


async def _save_daily_count(session: AsyncSession, day: str, count: int) -> None:
    await session.execute(text(UPSERT_DAILY_SQL), {"day": day, "count": count})


async def _send(sender: Sender, text: str) -> str | None:
    try:
        return await sender(text)
    except Exception as exc:
        logger.error("SMS: ошибка отправки: %s", exc)
        return None


async def process(
    level: float,
    accidents: int,
    session: AsyncSession,
    *,
    enabled: bool,
    sender: Sender,
    now: datetime,
) -> None:
    if not enabled:
        return

    events = active_events(level, accidents)
    states = await _load_states(session)
    day = _day_key(now)
    daily_count = await _load_daily_count(session, day)

    for event_key in EVENT_KEYS:
        state = states.get(event_key, EventState())
        if event_key in events:
            state.active = True
            if daily_count < DAILY_LIMIT and _should_send(state, now):
                sms_id = await _send(sender, render_text(event_key, level))
                state.last_attempt_at = now
                if sms_id is None:
                    state.last_error = "send failed"
                else:
                    state.last_sms_at = now
                    state.last_error = None
                    state.count += 1
                    daily_count += 1
        else:
            state.active = False
            state.count = 0
        states[event_key] = state

    await _save_states(session, states)
    if daily_count:
        await _save_daily_count(session, day, daily_count)
    await session.commit()
