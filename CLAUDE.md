# TankBot — знания о проекте

Файл знаний для Claude Code (проектный `CLAUDE.md`): описание, архитектура и правила работы с проектом.

## Что это

Telegram-бот контроля уровня жидкости в резервуаре (ёмкости) с насосом. Каждые 15 секунд опрашивает ПЛК по Modbus, сохраняет уровень в SQLite, строит графики, рассылает тревоги в Telegram и SMS (smsc.ru).

- Рабочая копия на сервере: `/home/azimut/Bots/TankBot`
- Репозиторий: `git@github.com:oooazimut/TankBot.git`, ветка `main`
- Процесс: pm2 `tankbot` (Python из `./venv`, cwd — каталог бота)
- Стек: Python 3.12, aiogram 3 + aiogram_dialog, Redis (FSM), APScheduler, SQLAlchemy 2 async + aiosqlite, pymodbus 3.8, matplotlib, pydantic-settings, aiohttp.

## Запуск и эксплуатация

- Перезапуск: `/usr/local/bin/pm2 restart tankbot`
- Логи: `~/.pm2/logs/tankbot-error.log` (корневой уровень WARNING; для `service.sms` включён INFO)
- Тесты: `cd ~/Bots/TankBot && venv/bin/python -m unittest discover -s tests -p "test_*.py" -v` (27 тестов, без сети)
- БД: `tankctrl.db` (SQLite); читать: `sqlite3 -readonly tankctrl.db "..."`
- Конфиг: `.env` (в git не хранится), вложенные ключи через `__`
- Перед изменением кода подгружай скилл `ub-mode` (глобальное правило в `~/.claude/CLAUDE.md`)

## Структура кода

- `tankbot.py` — точка входа: логирование, создание таблиц `sms_events`/`sms_daily`, планировщик (опрос каждые 15 с, `check_alarm` в 09:00), RedisStorage, middlewares, polling.
- `config.py` — pydantic-settings: `Settings`, `SmsSettings`, `ModbusSettings`, `TankVars`, `Alarms`.
- `routers.py`, `dialogs.py`, `handlers.py`, `states.py` — Telegram-интерфейс (вход по общему паролю, меню, текущий уровень, календарь/архив).
- `custom/` — календарь на Babel, `MediaIdStorage` (всегда None → картинки перезагружаются).
- `service/modbus.py` — Modbus-клиент и опрос.
- `service/los.py` — опрос/сохранение/тревоги (Telegram) и вызов SMS-политики.
- `service/alarm_state.py` — классификация уровня в одном месте.
- `service/mailing.py` — рассылка Telegram по пользователям из БД.
- `service/sms.py` — HTTP-клиент smsc.ru.
- `service/sms_policy.py` — политика SMS-событий и суточный лимит.
- `service/plot.py` — графики matplotlib (`media/curr_level.png`, `media/l_history.png`).
- `db/models.py`, `db/repo/` — модели `User`, `Level` и запросы.
- `tests/test_sms_policy.py` — тесты SMS-политики (unittest, временная SQLite, фейковые часы/отправитель).

## Modbus и данные

- Шлюз из `MODBUS__HOST`, порты `MODBUS__PORT_L2TP` / `MODBUS__PORT_PPTP`; порты чередуются, после 5 неудачных подключений — переключение.
- Чтение holding-регистров 512–516, slave 16:
  - 512–513 — уровень float32 (байты переставляются);
  - 514 — код аварии (`accidents`);
  - 515–516 — ток насоса float32.
- После каждого успешного чтения `keep_register()` пишет `1` в регистр 517 (slave 16) — «костыль» удержания/сброса звуковой сигнализации.
- Модели: `Level(level, timestamp)` в таблице `levels`; `User(id Telegram, username)` в `users`.
- Таблицы SMS: `sms_events(event_key, active, last_sms_at, count, last_attempt_at, last_error)` и `sms_daily(day, count)`.
- Alembic в проекте — заглушка (`pass`), `create_all` нет; новые таблицы создаются через `CREATE TABLE IF NOT EXISTS` в `tankbot.py`.

## Пороги и классификация уровня (`service/alarm_state.py`)

Пороги в `.env` (`TANK__*`), текущие значения: low_border=4, high_border=19, warning=10, critical=15, pump_on=6.2.

- `failure`: level < low_border или > high_border → «Авария датчика уровня!»
- `warning`: warning < level <= critical → «Первый критический уровень...» (1-й критический)
- `critical`: critical < level <= high_border → «Второй критический уровень...» (2-й критический)
- `lack_of_power`: нормальная зона и level >= pump_on → «Возможно, насос неисправен...» (уровень выше порога включения насоса)
- иначе `None` (норма).

## Тревоги в Telegram (`service/los.py`, `service/mailing.py`)

- `poll_and_save` каждые 15 с: читает ПЛК, при переходе уровня между категориями шлёт TG-тревогу (`check_level`), при смене кода аварии (`check_accidents`) шлёт TG-тревогу, лог «Насос работает» (`should_log_pump_working`, порог ≥ 3 А — `PUMP_WORKING_LOG_THRESHOLD`) временно отключён флагом `PUMP_WORKING_LOG_ENABLED = False`, сохраняет уровень, вызывает `sms_policy.process`.
- Коды аварий (регистр 514): 1 — превышение тока; 2 — неисправен насос/засор; 3 — оба сообщения.
- Валидация аварии 2 по току (`effective_accidents` в `service/alarm_state.py`): при токе ниже 3 А (`DEFECTIVE_PUMP_MIN_CURRENT`) код 2 игнорируется (эффективный 0), код 3 превращается в 1 (остаётся только превышение тока). Применяется в `poll_and_save` к Telegram и SMS.
- Временно отключены аварии по току: `ACCIDENT_ALARMS_ENABLED = False` в `service/alarm_state.py` (передаётся в `effective_accidents(..., enabled=...)` в `poll_and_save`); коды 1/2/3 не уходят ни в Telegram, ни в SMS, уровневые тревоги работают. Для возврата — `True` и рестарт.
- `check_alarm` ежедневно в 09:00: по последнему уровню отправляет TG-статус (failure/warning/critical/lack_of_power).
- `send_message` рассылает всем пользователям из `users`; кнопка «Сброс» добавляется ко всем тревогам, кроме `POSSIBLY_LACK_OF_POWER`.
- Пользователь попадает в `users`, введя общий пароль `PASSWD` в `/start`; после этого пароль больше не спрашивается.
- Кнопка «Сброс» (`routers.py:reset_warning`) сейчас не работает: вызывает `create_modbus_client()` без обязательного `port` → `TypeError`; по замыслу пишет 517=1, ждёт 1 с, пишет 517=0.

## SMS (`service/sms.py`, `service/sms_policy.py`)

Провайдер — smsc.ru (HTTP API, `login`+`psw` или `apikey`, `fmt=3`).
Переменные `.env`: `SMS__ENABLED`, `SMS__PHONE`, `SMS__SENDER`, `SMS__LOGIN`/`SMS__PASSWORD` или `SMS__APIKEY`.

Текущее состояние: один получатель — тестовый Йота-номер `+79996428028` (в будущем `+79188549323`, МТС), отправитель `Azimut`; на телефоне при «замене на общее имя» отображается `VERY` (в истории smsc `AUTHMSG~Azimut`), тариф ~37 ₽/SMS без абонплаты. Тестовый режим smsc выключен; баланс ограничен.

События SMS (только критичные): `sensor_failure`, `second_crit`, `lack_of_power`, `accident_1`, `accident_2`, `accident_3`. «Первый критический» (`warning`) — только Telegram. Ежедневная проверка 09:00 отдельную SMS не шлёт.

Политика (`sms_policy.process` вызывается из опроса; не зависит от факта отправки в Telegram):

- появление события → SMS; пока событие активно — напоминания не чаще раза в 6 часов; не более 10 SMS на одно непрерывное событие;
- при исчезновении события `active=0`, `count=0`, но `last_sms_at` сохраняется (защита от дребезга);
- ошибка отправки: `last_attempt_at=now`, повтор не раньше чем через 10 минут, `count` и суточный счётчик не растут;
- глобальный суточный лимит: `DAILY_LIMIT = 1` SMS на календарные сутки Europe/Moscow, счётчик в `sms_daily`;
- тексты короткие (до 70 символов кириллицы, 1 сегмент) — в `TEXTS`;
- после успешной отправки `send_sms` запускает фоновый `poll_status` (30/60/120 с) и пишет INFO в лог; статусы: 0 — передано оператору, 1 — доставлено, 20 — не доставлено и т.д.;
- фактический отчёт о доставке у операторов может приходить с большой задержкой (наблюдалось ~32 мин), поэтому `poll_status` может не успеть зафиксировать финальный статус — смотреть историю smsc (`get.php?get_messages=1`).

## Известные особенности и долг

- Лог `~/.pm2/logs/tankbot-error.log` большой (169 МБ+) и без ротации; строка «Насос работает, ток равен…» пишется при токе ≥ 3 А (`PUMP_WORKING_LOG_THRESHOLD`), но сейчас лог временно отключён флагом `PUMP_WORKING_LOG_ENABLED = False`.
- Таблица `levels` растёт без очистки (миллионы строк, ~240 МБ); политики retention нет.
- `alembic` — заглушка; `CURR_SENSOR_FAILURE` в конфиге есть, но нигде не используется.
- `send_message` глотает `TelegramBadRequest`; повторной доставки нет.
- Кнопка «Сброс» не работает (см. выше).
- `poll_status` (30/60/120 с) короче реальной задержки отчётов операторов; увеличение расписания отложено до стабилизации сети оператора.
- `media/l_history.png` отслеживается git и постоянно меняется после построения графиков.
- SMS дорогие (~37 ₽), поэтому суточный лимит 1; при смене номера получателя обновить `SMS__PHONE` и перезапустить бота.
