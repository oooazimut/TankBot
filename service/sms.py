"""Клиент smsc.ru: отправка SMS и проверка статуса доставки."""

import asyncio
import logging

import aiohttp

from config import settings

logger = logging.getLogger(__name__)

SEND_URL = "https://smsc.ru/sys/send.php"
STATUS_URL = "https://smsc.ru/sys/status.php"
TIMEOUT = aiohttp.ClientTimeout(total=5)
STATUS_DELAYS = (30, 60, 120)
STATUS_NAMES = {
    -3: "не найден",
    -1: "в очереди",
    0: "передано оператору",
    1: "доставлено",
    2: "прочитано",
    20: "не доставлено",
}


def mask_phone(phone: str) -> str:
    if len(phone) <= 6:
        return "***"
    return f"{phone[:4]}***{phone[-2:]}"


def _auth_params() -> dict[str, str] | None:
    apikey = settings.sms.apikey.get_secret_value().strip()
    if apikey:
        return {"apikey": apikey}
    login = settings.sms.login.strip()
    password = settings.sms.password.get_secret_value()
    if not login or not password:
        logger.error("SMS: не заданы apikey или login/password")
        return None
    return {"login": login, "psw": password}


async def _get_json(url: str, params: dict) -> dict | None:
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
            async with session.get(url, params=params) as response:
                response.raise_for_status()
                return await response.json(content_type=None)
    except Exception as exc:
        logger.error("SMS: ошибка запроса к smsc.ru: %s", exc)
        return None


async def send_sms(text: str) -> str | None:
    if not settings.sms.enabled:
        return None
    auth = _auth_params()
    if auth is None:
        return None

    params = {
        **auth,
        "phones": settings.sms.phone,
        "mes": text,
        "fmt": "3",
        "charset": "utf-8",
        "cost": "0",
    }
    if settings.sms.sender:
        params["sender"] = settings.sms.sender

    data = await _get_json(SEND_URL, params)
    if not data:
        return None
    if "error" in data:
        logger.error(
            "SMS: smsc.ru error %s: %s", data.get("error_code"), data.get("error")
        )
        return None

    sms_id = str(data.get("id", "")).strip()
    if not sms_id:
        logger.error("SMS: smsc.ru не вернул id: %s", data)
        return None

    logger.info("SMS отправлена: id=%s to=%s", sms_id, mask_phone(settings.sms.phone))
    asyncio.create_task(poll_status(sms_id))
    return sms_id


async def get_status(sms_id: str) -> int | None:
    auth = _auth_params()
    if auth is None:
        return None

    data = await _get_json(
        STATUS_URL,
        {
            **auth,
            "phone": settings.sms.phone,
            "id": sms_id,
            "fmt": "3",
        },
    )
    if not data:
        return None
    if "error" in data:
        logger.error("SMS статус id=%s: %s", sms_id, data.get("error"))
        return None
    try:
        return int(data.get("status"))
    except (TypeError, ValueError):
        return None


async def poll_status(sms_id: str) -> None:
    for delay in STATUS_DELAYS:
        await asyncio.sleep(delay)
        status = await get_status(sms_id)
        if status is None:
            continue
        name = STATUS_NAMES.get(status, f"статус {status}")
        logger.info("SMS статус id=%s: %s", sms_id, name)
        if status in (1, 2, 20, -3):
            return
    logger.info("SMS статус id=%s: подтверждение не получено", sms_id)
