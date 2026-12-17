"""Классификация состояния уровня. Пороги живут в одном месте."""

from config import settings

DEFECTIVE_PUMP_MIN_CURRENT = 3.0
PUMP_WORKING_LOG_THRESHOLD = 3.0
PUMP_WORKING_LOG_ENABLED = False  # временно отключён лог «Насос работает»
ACCIDENT_ALARMS_ENABLED = False  # временно отключены аварии по току (коды 1/2/3)


def is_failure(level: float) -> bool:
    return level < settings.tank.low_border or level > settings.tank.high_border


def is_warning(level: float) -> bool:
    return settings.tank.warning < level <= settings.tank.critical


def is_critical(level: float) -> bool:
    return settings.tank.critical < level <= settings.tank.high_border


def classify_level(level: float) -> str | None:
    if is_failure(level):
        return "failure"
    if is_warning(level):
        return "warning"
    if is_critical(level):
        return "critical"
    if level >= settings.tank.pump_on:
        return "lack_of_power"
    return None


def effective_accidents(accidents: int, current: float, *, enabled: bool = True) -> int:
    """Аварии по току отключены флагом; код 2 игнорируется при токе ниже 3 А."""
    if not enabled:
        return 0
    if current < DEFECTIVE_PUMP_MIN_CURRENT:
        if accidents == 2:
            return 0
        if accidents == 3:
            return 1
    return accidents


def should_log_pump_working(current: float, *, enabled: bool = True) -> bool:
    return enabled and current >= PUMP_WORKING_LOG_THRESHOLD
