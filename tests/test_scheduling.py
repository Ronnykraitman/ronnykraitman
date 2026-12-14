"""Unit and HTTP integration tests for interview scheduling rules and anti-spam flow."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from starlette.testclient import TestClient

import scheduling
import server

TZ = ZoneInfo("Asia/Jerusalem")


class FakeCalendar:
    def __init__(self, busy: list[tuple[datetime, datetime]] | None = None) -> None:
        self.busy: list[tuple[datetime, datetime]] = list(busy or [])
        self.created_events: list[dict] = []

    async def get_busy_intervals(self, time_min: datetime, time_max: datetime):
        return [(s, e) for s, e in self.busy if s < time_max and e > time_min]

    async def create_interview_event(self, **kwargs):
        self.created_events.append(kwargs)
        self.busy.append((kwargs["start"], kwargs["end"]))
        return {"id": f"evt-{len(self.created_events)}"}


class FakeMailer:
    def __init__(self) -> None:
        self.verifications: list[dict] = []
        self.confirmations: list[dict] = []

    async def send_verification_email(self, **kwargs):
        self.verifications.append(kwargs)

    async def send_confirmed_emails(self, **kwargs):
        self.confirmations.append(kwargs)


def _test_config() -> scheduling.ScheduleConfig:
    return scheduling.ScheduleConfig(
        interviews_calendar_id="interviews@group.calendar.google.com",
        personal_calendar_id="ronnykraitman@gmail.com",
        service_account_file="secrets/fake.json",
        service_account_json=None,
        gmail_user="ronnykraitman@gmail.com",
        gmail_app_password="abcd-efgh-ijkl-mnop",
        notify_email="ronnykraitman@gmail.com",
        signing_secret="test-secret-key-for-hmac-32-bytes",
        public_base_url="https://ronnykraitman.com",
        timezone_name="Asia/Jerusalem",
    )


class TestSlotRules(unittest.TestCase):
    def test_excludes_friday_saturday_and_respects_hours_and_max_3(self):
        # Wednesday Dec 16, 2026 at 12:00 Israel time -> earliest is Thu Dec 17 12:00;
        # Fri Dec 18 & Sat Dec 19 MUST be skipped; Sun Dec 20..Wed Dec 23 allowed.
        now = datetime(2026, 12, 16, 12, 0, tzinfo=TZ)
        slots = scheduling.compute_available_slots(now, [], TZ)

        self.assertEqual(len(slots), 3)
        for start, end in slots:
            self.assertEqual(end - start, timedelta(minutes=30))
            self.assertIn(start.weekday(), {6, 0, 1, 2, 3})  # Sun-Thu only
            self.assertGreaterEqual(start, now + timedelta(hours=24))
            self.assertLessEqual(end, now + timedelta(days=7))
            in_morning = time(10, 45) <= start.time() and end.time() <= time(12, 30)
            in_afternoon = time(14, 30) <= start.time() and end.time() <= time(16, 0)
            self.assertTrue(in_morning or in_afternoon, f"Slot outside windows: {start} - {end}")

    def test_allows_three_slots_on_same_day_when_other_days_are_busy(self):
        # Sunday Dec 13, 2026 at 09:00 -> Mon Dec 14..Thu Dec 17 open.
        # Block Tue, Wed, Thu, Sun completely -> should still return 3 slots on Monday Dec 14!
        now = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
        busy = [
            (datetime(2026, 12, 15, 0, 0, tzinfo=TZ), datetime(2026, 12, 21, 0, 0, tzinfo=TZ)),
        ]
        slots = scheduling.compute_available_slots(now, busy, TZ)

        self.assertEqual(len(slots), 3)
        self.assertTrue(all(s.date().isoformat() == "2026-12-14" for s, _ in slots))
        # Ensure non-overlapping
        for i in range(len(slots) - 1):
            self.assertLessEqual(slots[i][1], slots[i + 1][0])

    def test_personal_conflict_blocks_overlapping_slot(self):
        now = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
        # Block Mon Dec 14 10:30-11:30 and block Tue-Sun
        busy = [
            (datetime(2026, 12, 14, 10, 30, tzinfo=TZ), datetime(2026, 12, 14, 11, 30, tzinfo=TZ)),
            (datetime(2026, 12, 15, 0, 0, tzinfo=TZ), datetime(2026, 12, 21, 0, 0, tzinfo=TZ)),
        ]
        slots = scheduling.compute_available_slots(now, busy, TZ, seed="secret")
        self.assertEqual(len(slots), 3)
        for s, e in slots:
            self.assertFalse(s < busy[0][1] and e > busy[0][0])

    def test_mixes_hours_and_windows_deterministically(self):
        now = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
        slots_a = scheduling.compute_available_slots(now, [], TZ, seed="my-secret")
        slots_b = scheduling.compute_available_slots(now, [], TZ, seed="my-secret")

        # Deterministic on repeat calls (anti-enumeration)
        self.assertEqual(slots_a, slots_b)
        self.assertEqual(len(slots_a), 3)
        # All 3 start times are distinct (never 10:45 three times)
        self.assertEqual(len({s.time() for s, _ in slots_a}), 3)
        # Mixes morning (<13:00) and afternoon (>=14:00) windows
        has_morning = any(s.hour < 13 for s, _ in slots_a)
        has_afternoon = any(s.hour >= 14 for s, _ in slots_a)
        self.assertTrue(has_morning and has_afternoon, f"Expected morning+afternoon mix, got {slots_a}")


class TestEndToEndHttpFlow(unittest.TestCase):
    def setUp(self):
        self.fake_cal = FakeCalendar()
        self.fake_mailer = FakeMailer()
        server.scheduler = scheduling.InterviewScheduler(
            _test_config(),
            calendar_client=self.fake_cal,
            mailer=self.fake_mailer,
        )
        # Skip lifespan (which requires GEMINI_API_KEY) by constructing TestClient without context manager
        self.client = TestClient(server.app)

    def test_full_anti_spam_booking_flow(self):
        # 1. Fetch 3 available slots
        r_slots = self.client.get("/api/interview/slots")
        self.assertEqual(r_slots.status_code, 200)
        body = r_slots.json()
        self.assertEqual(body["timezone"], "Asia/Jerusalem")
        self.assertEqual(len(body["slots"]), 3)
        slot_token = body["slots"][0]["token"]

        # 2. Tampered slot token must be rejected
        r_bad = self.client.post(
            "/api/interview/request",
            json={
                "slot_token": slot_token + "tampered",
                "name": "Agam Cohen",
                "email": "agam@acme.ai",
                "company": "Acme AI",
            },
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertEqual(len(self.fake_mailer.verifications), 0)

        # 3. Honeypot submission silently succeeds without sending email or booking
        r_bot = self.client.post(
            "/api/interview/request",
            json={
                "slot_token": slot_token,
                "name": "Spam Bot",
                "email": "bot@spam.example",
                "company": "BotCo",
                "website": "https://spam.example",
            },
        )
        self.assertEqual(r_bot.status_code, 200)
        self.assertEqual(len(self.fake_mailer.verifications), 0)

        # 4. Real booking request -> sends verification email, does NOT write calendar yet
        r_req = self.client.post(
            "/api/interview/request",
            json={
                "slot_token": slot_token,
                "name": "Agam Cohen",
                "email": "agam@acme.ai",
                "company": "Acme AI",
                "role": "Staff AI Engineer",
            },
        )
        self.assertEqual(r_req.status_code, 200)
        self.assertEqual(len(self.fake_mailer.verifications), 1)
        self.assertEqual(len(self.fake_cal.created_events), 0)

        confirm_url = self.fake_mailer.verifications[0]["confirm_url"]
        token = parse_qs(urlparse(confirm_url).query)["token"][0]
        # Opaque token: short random string, zero base64-encoded JSON/PII in URL
        self.assertLessEqual(len(token), 48)
        self.assertNotIn(".", token)
        self.assertNotIn("agam", token.lower())
        self.assertNotIn("acme", token.lower())

        # 5. GET confirm page (e.g. email scanner) MUST NOT create event
        r_get = self.client.get(f"/interview/confirm?token={token}")
        self.assertEqual(r_get.status_code, 200)
        self.assertIn("Confirm Interview", r_get.text)
        self.assertEqual(len(self.fake_cal.created_events), 0)

        # 6. POST confirm -> creates event on Interviews calendar + sends visitor & host emails
        r_post = self.client.post("/interview/confirm", data={"token": token})
        self.assertEqual(r_post.status_code, 200)
        self.assertIn("Interview confirmed!", r_post.text)
        self.assertEqual(len(self.fake_cal.created_events), 1)
        self.assertEqual(len(self.fake_mailer.confirmations), 1)

        # 7. Duplicate POST with same token is idempotent (no second calendar event)
        r_dup = self.client.post("/interview/confirm", data={"token": token})
        self.assertEqual(r_dup.status_code, 200)
        self.assertEqual(len(self.fake_cal.created_events), 1)

        # 8. .ics endpoint serves valid RFC 5545 calendar file
        r_ics = self.client.get(f"/interview/ics?token={token}")
        self.assertEqual(r_ics.status_code, 200)
        self.assertIn("text/calendar", r_ics.headers["content-type"])
        self.assertIn("BEGIN:VCALENDAR", r_ics.text)
        self.assertIn("BEGIN:VEVENT", r_ics.text)
        self.assertTrue(re.search(r"DTSTART:\d{8}T\d{6}Z", r_ics.text))


if __name__ == "__main__":
    unittest.main()
