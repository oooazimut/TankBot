import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from service import sms_policy


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


class SmsPolicyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = Path(self.tmp.name) / "test.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(sms_policy.CREATE_TABLE_SQL)
            await conn.exec_driver_sql(sms_policy.CREATE_DAILY_TABLE_SQL)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.sent = []
        self.clock = FakeClock()
        self.fail_send = False

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmp.cleanup()

    async def sender(self, text: str) -> str | None:
        if self.fail_send:
            return None
        self.sent.append(text)
        return f"sms-{len(self.sent)}"

    async def process(self, level: float, accidents: int = 0):
        async with self.Session() as session:
            await sms_policy.process(
                level,
                accidents,
                session,
                enabled=True,
                sender=self.sender,
                now=self.clock.now,
            )

    def test_level_boundaries(self):
        cases = [
            (3.9, {"sensor_failure"}),
            (4.0, set()),
            (6.2, {"lack_of_power"}),
            (10.0, {"lack_of_power"}),
            (10.1, set()),
            (15.0, set()),
            (15.1, {"second_crit"}),
            (19.0, {"second_crit"}),
            (19.1, {"sensor_failure"}),
        ]
        for level, expected in cases:
            with self.subTest(level=level):
                self.assertEqual(sms_policy.active_events(level, 0), expected)

    async def test_second_crit_sends_once(self):
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("2-й крит", self.sent[0])
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)

    async def test_reminder_after_six_hours(self):
        self.clock.now = datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc)
        await self.process(16.0)
        self.clock.advance(hours=5, minutes=59)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(minutes=1)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 2)

    async def test_max_ten_sms(self):
        await self.process(16.0)
        for _ in range(9):
            self.clock.advance(days=1)
            await self.process(16.0)
        self.assertEqual(len(self.sent), 10)
        self.clock.advance(days=1)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 10)

    async def test_first_crit_is_telegram_only(self):
        await self.process(12.0)
        self.assertEqual(self.sent, [])

    async def test_sensor_failure_and_lack_of_power_are_separate_events(self):
        await self.process(20.0)
        self.clock.advance(days=1)
        await self.process(7.0)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("датчика", self.sent[0])
        self.assertIn("насос не включился", self.sent[1])

    async def test_clear_then_reappear_within_six_hours_suppressed(self):
        self.clock.now = datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc)
        await self.process(16.0)
        await self.process(5.0)
        self.clock.advance(hours=1)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(hours=5)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 2)

    async def test_reappear_after_six_hours_sends(self):
        self.clock.now = datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc)
        await self.process(16.0)
        await self.process(5.0)
        self.clock.advance(hours=6)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 2)

    async def test_flapping_lack_of_power_not_spammed(self):
        self.clock.now = datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc)
        await self.process(6.3)
        for _ in range(23):
            self.clock.advance(minutes=15)
            await self.process(6.1)
            await self.process(6.3)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(minutes=15)
        await self.process(6.1)
        await self.process(6.3)
        self.assertEqual(len(self.sent), 2)

    async def test_category_change_is_new_event(self):
        await self.process(16.0)
        self.clock.advance(days=1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 2)

    async def test_accident_codes_are_events(self):
        await self.process(5.0, 1)
        await self.process(5.0, 1)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(days=1)
        await self.process(5.0, 2)
        self.assertEqual(len(self.sent), 2)
        self.clock.advance(days=1)
        await self.process(5.0, 3)
        self.assertEqual(len(self.sent), 3)
        self.assertIn("ток", self.sent[0])
        self.assertIn("засор", self.sent[1])
        self.assertIn("ток", self.sent[2])
        self.assertIn("неисправен насос", self.sent[2])

    async def test_unknown_accident_code_ignored(self):
        await self.process(5.0, 9)
        self.assertEqual(self.sent, [])

    async def test_state_survives_restart(self):
        self.clock.now = datetime(2026, 1, 1, 19, 0, tzinfo=timezone.utc)
        await self.process(16.0)
        self.clock.advance(hours=1)
        async with self.Session() as session:
            await sms_policy.process(
                16.0, 0, session,
                enabled=True, sender=self.sender, now=self.clock.now,
            )
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(hours=5)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 2)

    async def test_failed_send_retried_after_ten_minutes(self):
        self.fail_send = True
        await self.process(16.0)
        self.assertEqual(self.sent, [])
        self.clock.advance(minutes=5)
        self.fail_send = False
        await self.process(16.0)
        self.assertEqual(self.sent, [])
        self.clock.advance(minutes=5)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)

    async def test_disabled_does_nothing(self):
        async with self.Session() as session:
            await sms_policy.process(
                16.0, 0, session,
                enabled=False, sender=self.sender, now=self.clock.now,
            )
        self.assertEqual(self.sent, [])


    async def test_daily_limit_one(self):
        await self.process(16.0)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(days=1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 2)

    async def test_daily_limit_resets_at_midnight_moscow(self):
        self.clock.now = datetime(2026, 1, 1, 20, 0, tzinfo=timezone.utc)
        await self.process(16.0)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(hours=1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 2)

    async def test_daily_limit_survives_restart(self):
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(hours=1)
        async with self.Session() as session:
            await sms_policy.process(
                20.0, 0, session,
                enabled=True, sender=self.sender, now=self.clock.now,
            )
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(days=1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 2)

    async def test_failed_send_does_not_count_toward_daily_limit(self):
        self.fail_send = True
        await self.process(16.0)
        self.assertEqual(self.sent, [])
        self.fail_send = False
        self.clock.advance(minutes=10)
        await self.process(16.0)
        self.assertEqual(len(self.sent), 1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 1)
        self.clock.advance(days=1)
        await self.process(20.0)
        self.assertEqual(len(self.sent), 2)


if __name__ == "__main__":
    unittest.main()
