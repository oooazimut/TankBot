"""Классификация состояния уровня. Пороги живут в одном месте."""

from config import settings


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
