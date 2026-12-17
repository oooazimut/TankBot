from datetime import datetime, timezone

from aiogram import Bot
from apscheduler.executors.base import logging
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import settings
from db.models import Level
from db.repo import los
from service import sms_policy
from service.alarm_state import (
    ACCIDENT_ALARMS_ENABLED,
    PUMP_WORKING_LOG_ENABLED,
    classify_level,
    effective_accidents,
    is_critical,
    is_failure,
    is_warning,
    should_log_pump_working,
)
from service.mailing import send_message
from service.modbus import poll_registers
from service.sms import send_sms

logger = logging.getLogger(__name__)
default_accidents = 0


async def check_alarm(bot: Bot, db_pool: async_sessionmaker[AsyncSession]):
    txt = ""
    async with db_pool() as session:
        level = await los.get_last(session)
        if not level:
            return
        state = classify_level(level.level)
        if state == "failure":
            txt = settings.alarms.SENSOR_FAILURE
        elif state == "warning":
            txt = settings.alarms.FIRST_CRIT_LEVEL
        elif state == "critical":
            txt = settings.alarms.SECOND_CRIT_LEVEL
        elif state == "lack_of_power":
            txt = settings.alarms.POSSIBLY_LACK_OF_POWER

        if txt:
            await send_message(txt, session, bot)


async def check_level(
    level: float, prev_level: float, bot: Bot, session: AsyncSession
) -> None:
    txt = ""
    match prev_level, level:
        case p, c if not is_failure(p) and is_failure(c):
            txt = settings.alarms.SENSOR_FAILURE
        case p, c if not is_warning(p) and is_warning(c):
            txt = settings.alarms.FIRST_CRIT_LEVEL
        case p, c if not is_critical(p) and is_critical(c):
            txt = settings.alarms.SECOND_CRIT_LEVEL
        case p, c if p < settings.tank.pump_on and c >= settings.tank.pump_on:
            txt = settings.alarms.POSSIBLY_LACK_OF_POWER

    if txt:
        await send_message(txt, session, bot)


async def check_accidents(accidents: int, session: AsyncSession, bot: Bot):
    txt = ""
    match accidents:
        case 1:
            txt = settings.alarms.HIGH_CURRENT_FAILURE
        case 2:
            txt = settings.alarms.POSSIBLY_DEFECTIVE_PUMP
        case 3:
            txt = (
                settings.alarms.HIGH_CURRENT_FAILURE
                + "\n"
                + settings.alarms.POSSIBLY_DEFECTIVE_PUMP
            )
    if txt:
        await send_message(txt, session, bot)


async def poll_and_save(bot: Bot, db_pool: async_sessionmaker[AsyncSession]):
    global default_accidents
    rr = await poll_registers(512, 5)

    if not rr:
        logger.error("Не получены данные по модбас!")
        return

    async with db_pool() as session:
        accidents = effective_accidents(
            rr["accidents"], rr["current"], enabled=ACCIDENT_ALARMS_ENABLED
        )
        curr_level = Level(level=rr["level"])
        prev_level = await los.get_last(session)
        if prev_level:
            await check_level(
                curr_level.level,
                prev_level.level,
                bot,
                session,
            )

        if accidents and accidents != default_accidents:
            await check_accidents(accidents, session, bot)

        if should_log_pump_working(rr["current"], enabled=PUMP_WORKING_LOG_ENABLED):
            logger.warning(f"Насос работает, ток равен: {rr['current']}")

        default_accidents = accidents
        await los.new(session, curr_level)

        try:
            await sms_policy.process(
                rr["level"],
                accidents,
                session,
                enabled=settings.sms.enabled,
                sender=send_sms,
                now=datetime.now(timezone.utc),
            )
        except Exception as exc:
            logger.error("Ошибка SMS-политики: %s", exc)
