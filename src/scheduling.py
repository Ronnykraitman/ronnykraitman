"""Interview scheduling service: Google Calendar (Service Account) + Gmail SMTP confirmation.

Security & privacy design:
- The LLM never sees calendar data or timestamps; only the frontend booking card talks to these endpoints.
- Strict server-side allowlist: Sun-Thu, 10:45-12:30 & 14:30-16:00 Asia/Jerusalem, 30-min slots,
  min 24h lead time, max 7 days ahead, capped at 3 deterministically chosen slots.
- Conflict checks use Google Calendar's freeBusy.query across both the dedicated Interviews calendar
  and the personal calendar (free/busy only, zero event metadata).
- Each offered slot and email confirmation link uses a short, cryptographically random opaque
  token stored server-side in SQLite (zero PII or timestamps in URLs or server logs).
- Anti-spam: per-IP & per-email rate limits, honeypot check, and two-step email confirmation
  (GET renders confirmation page; POST executes the calendar insert so email link scanners can't auto-book).
"""
from __future__ import annotations

import asyncio
import base64
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from email.message import EmailMessage
import hashlib
import html
import json
import logging
import os
from pathlib import Path
import random
import re
import secrets
import smtplib
import sqlite3
import time as monotonic_time
from urllib.parse import quote
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
import httpx

log = logging.getLogger("ronnyk.scheduling")

CALENDAR_SCOPES = ("https://www.googleapis.com/auth/calendar",)
FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"
EVENTS_URL_TEMPLATE = "https://www.googleapis.com/calendar/v3/calendars/{calendar_id}/events"

# Python weekday(): Monday=0 ... Thursday=3, Friday=4, Saturday=5, Sunday=6
ALLOWED_WEEKDAYS = frozenset({6, 0, 1, 2, 3})  # Sunday - Thursday
DAILY_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(10, 45), time(12, 30)),
    (time(14, 30), time(16, 0)),
)
SLOT_DURATION = timedelta(minutes=30)
SLOT_STEP = timedelta(minutes=15)  # lets us fit around personal busy blocks while keeping clean times
MIN_LEAD_TIME = timedelta(hours=24)
LOOKAHEAD_DAYS = 7
MAX_RETURNED_SLOTS = 3

SLOT_TOKEN_TTL_SECONDS = 20 * 60       # 20 minutes to submit the form after viewing slots
CONFIRM_TOKEN_TTL_SECONDS = 30 * 60    # 30 minutes to click the email confirmation link
SLOTS_CACHE_TTL_SECONDS = 120          # 2 minutes server-side cache to resist rapid polling

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


class SchedulingError(Exception):
    """Domain error with an HTTP status code and safe user-facing message."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ScheduleConfig:
    interviews_calendar_id: str
    personal_calendar_id: str | None
    service_account_file: str | None
    service_account_json: str | None
    gmail_user: str
    gmail_app_password: str
    notify_email: str
    signing_secret: str
    public_base_url: str
    db_path: str = ":memory:"
    timezone_name: str = "Asia/Jerusalem"
    host_name: str = "Ronny Kraitman"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def calendar_configured(self) -> bool:
        return bool(self.interviews_calendar_id and (self.service_account_file or self.service_account_json))

    @property
    def email_configured(self) -> bool:
        return bool(self.gmail_user and self.gmail_app_password)

    @property
    def is_ready(self) -> bool:
        return self.calendar_configured and self.email_configured

    @classmethod
    def from_env(cls, root_dir: Path) -> ScheduleConfig:
        default_sa_path = root_dir / "secrets" / "google-service-account.json"
        sa_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
        if not sa_file and default_sa_path.is_file():
            sa_file = str(default_sa_path)

        sa_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip() or None
        interviews_cal = os.getenv("INTERVIEWS_CALENDAR_ID", "").strip()
        personal_cal = os.getenv("PERSONAL_CALENDAR_ID", "").strip() or None
        gmail_user = os.getenv("GMAIL_SMTP_USER", "").strip()
        gmail_pass = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
        notify_email = os.getenv("INTERVIEW_NOTIFY_EMAIL", "").strip() or gmail_user or "ronnykraitman@gmail.com"
        public_base_url = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

        # Prefer explicit secret so daily slot-shuffle seed stays stable across server restarts.
        signing_secret = os.getenv("INTERVIEW_SIGNING_SECRET", "").strip()
        if not signing_secret:
            seed = os.getenv("GEMINI_API_KEY") or gmail_pass or secrets.token_hex(32)
            signing_secret = hashlib.sha256(f"ronnyk-interview:{seed}".encode("utf-8")).hexdigest()

        db_path = os.getenv("INTERVIEW_DB_PATH", "").strip()
        if not db_path:
            db_path = str(root_dir / "secrets" / "scheduler.db")

        return cls(
            interviews_calendar_id=interviews_cal,
            personal_calendar_id=personal_cal,
            service_account_file=sa_file or None,
            service_account_json=sa_json,
            gmail_user=gmail_user,
            gmail_app_password=gmail_pass,
            notify_email=notify_email,
            signing_secret=signing_secret,
            public_base_url=public_base_url,
            db_path=db_path,
            timezone_name=os.getenv("INTERVIEW_TIMEZONE", "Asia/Jerusalem").strip() or "Asia/Jerusalem",
        )


class OpaqueTokenStore:
    """Server-side SQLite store for opaque slot and booking confirmation tokens.

    Tokens are 32-char URL-safe random strings; only their SHA-256 hash is indexed in SQLite
    and zero PII or calendar timestamps ever appear in URLs or server logs.
    """

    def __init__(self, db_path: str = ":memory:") -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS opaque_tokens (
                token_hash TEXT PRIMARY KEY,
                purpose TEXT NOT NULL,
                payload TEXT NOT NULL,
                expires_at REAL NOT NULL,
                confirmed_at REAL
            )
            """
        )
        self._conn.commit()

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _purge_expired(self, now_ts: float) -> None:
        # Keep confirmed booking rows for 24h so .ics download & friendly "already confirmed" work.
        self._conn.execute(
            "DELETE FROM opaque_tokens WHERE (confirmed_at IS NULL AND expires_at < ?) "
            "OR (confirmed_at IS NOT NULL AND confirmed_at < ?)",
            (now_ts, now_ts - 86400),
        )

    def issue(self, purpose: str, payload: dict, ttl_seconds: int) -> str:
        now_ts = datetime.now(timezone.utc).timestamp()
        token = secrets.token_urlsafe(24)
        self._purge_expired(now_ts)
        self._conn.execute(
            "INSERT INTO opaque_tokens (token_hash, purpose, payload, expires_at, confirmed_at) "
            "VALUES (?, ?, ?, ?, NULL)",
            (self._hash(token), purpose, json.dumps(payload, separators=(",", ":")), now_ts + ttl_seconds),
        )
        self._conn.commit()
        return token

    def lookup(self, token: str, expected_purpose: str) -> tuple[dict, bool]:
        if not isinstance(token, str) or len(token) < 16 or len(token) > 128:
            raise SchedulingError("This link or slot selection is invalid.", 400)
        now_ts = datetime.now(timezone.utc).timestamp()
        row = self._conn.execute(
            "SELECT purpose, payload, expires_at, confirmed_at FROM opaque_tokens WHERE token_hash = ?",
            (self._hash(token),),
        ).fetchone()
        if row is None or row["purpose"] != expected_purpose:
            raise SchedulingError("This link or slot selection is invalid or has expired.", 400)
        already_confirmed = row["confirmed_at"] is not None
        if not already_confirmed and now_ts > row["expires_at"]:
            raise SchedulingError("This link has expired. Please pick a fresh slot in the chat.", 410)
        return json.loads(row["payload"]), already_confirmed

    def mark_confirmed(self, token: str) -> None:
        now_ts = datetime.now(timezone.utc).timestamp()
        self._conn.execute(
            "UPDATE opaque_tokens SET confirmed_at = ? WHERE token_hash = ? AND confirmed_at IS NULL",
            (now_ts, self._hash(token)),
        )
        self._conn.commit()


class SlidingWindowLimiter:
    """Simple in-memory sliding-window rate limiter keyed by IP or email."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int) -> bool:
        now = monotonic_time.monotonic()
        cutoff = now - window_seconds
        bucket = self._hits[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        # Keep memory bounded if many unique keys appear over time
        if len(self._hits) > 5000:
            stale = [k for k, q in self._hits.items() if not q or q[-1] <= cutoff]
            for k in stale:
                del self._hits[k]
        return True


def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _overlaps(start: datetime, end: datetime, busy_intervals: list[tuple[datetime, datetime]]) -> bool:
    return any(start < b_end and end > b_start for b_start, b_end in busy_intervals)


def _slot_window_index(start: datetime) -> int:
    for idx, (win_start_t, win_end_t) in enumerate(DAILY_WINDOWS):
        if win_start_t <= start.time() < win_end_t:
            return idx
    return 0


def compute_available_slots(
    now: datetime,
    busy_intervals: list[tuple[datetime, datetime]],
    tz: ZoneInfo,
    max_slots: int = MAX_RETURNED_SLOTS,
    seed: str = "",
) -> list[tuple[datetime, datetime]]:
    """Deterministically pick up to `max_slots` varied, non-overlapping 30-min slots in the next 7 days.

    Rules enforced strictly in code:
    - Sun-Thu only (no Friday or Saturday) in `tz`
    - Daily windows: 10:45-12:30 and 14:30-16:00 in `tz`
    - Starts at least 24h after `now` and within the next 7 days
    - Zero overlap with `busy_intervals`
    - Anti-pattern & anti-enumeration: deterministically mixes days, morning/afternoon windows,
      and start times using a server-secret + date seed so refreshing returns the exact same
      3 slots while never repeating the same hour every day.
    """
    now_local = now.astimezone(tz)
    earliest = now_local + MIN_LEAD_TIME
    latest = now_local + timedelta(days=LOOKAHEAD_DAYS)

    # Collect all valid 30-min candidates grouped by local calendar date.
    by_day: list[list[tuple[datetime, datetime]]] = []
    start_date = earliest.date()
    end_date = latest.date()
    day_count = (end_date - start_date).days + 1

    for offset in range(day_count):
        day = start_date + timedelta(days=offset)
        if day.weekday() not in ALLOWED_WEEKDAYS:
            continue
        day_slots: list[tuple[datetime, datetime]] = []
        for win_start_t, win_end_t in DAILY_WINDOWS:
            win_start = datetime.combine(day, win_start_t, tzinfo=tz)
            win_end = datetime.combine(day, win_end_t, tzinfo=tz)
            cursor = win_start
            while cursor + SLOT_DURATION <= win_end:
                slot_end = cursor + SLOT_DURATION
                if (
                    cursor >= earliest
                    and slot_end <= latest
                    and not _overlaps(cursor, slot_end, busy_intervals)
                ):
                    day_slots.append((cursor, slot_end))
                cursor += SLOT_STEP
        if day_slots:
            by_day.append(day_slots)

    if not by_day:
        return []

    # Deterministic RNG seeded by server secret + current local date (stable on refresh,
    # unpredictable to visitors, naturally varies across days/weeks).
    digest = hashlib.sha256(f"{seed}:{now_local.date().isoformat()}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))

    # Shuffle day order and each day's candidate list deterministically.
    rng.shuffle(by_day)
    for slots in by_day:
        rng.shuffle(slots)

    chosen: list[tuple[datetime, datetime]] = []
    used_start_times: set[time] = set()
    window_counts: dict[int, int] = defaultdict(int)

    def pick_from_day(slots: list[tuple[datetime, datetime]]) -> tuple[datetime, datetime] | None:
        valid = [pair for pair in slots if not _overlaps(pair[0], pair[1], chosen)]
        if not valid:
            return None
        # Prefer: (1) a time-of-day not yet used, (2) whichever morning/afternoon window has
        # been used least so far. Because `valid` is already deterministically shuffled, ties
        # break naturally without favoring 10:45.
        valid.sort(
            key=lambda pair: (
                pair[0].time() in used_start_times,
                window_counts[_slot_window_index(pair[0])],
            )
        )
        return valid[0]

    # Round-robin across shuffled days so multiple days are mixed when available, while still
    # filling up to `max_slots` on the same day if fewer days have openings.
    while len(chosen) < max_slots:
        added_any = False
        for slots in by_day:
            pick = pick_from_day(slots)
            if pick is not None:
                chosen.append(pick)
                used_start_times.add(pick[0].time())
                window_counts[_slot_window_index(pick[0])] += 1
                added_any = True
                if len(chosen) >= max_slots:
                    break
        if not added_any:
            break

    chosen.sort(key=lambda pair: pair[0])
    return chosen


class GoogleCalendarClient:
    """Minimal async Google Calendar API v3 client backed by a Service Account."""

    def __init__(self, config: ScheduleConfig) -> None:
        self._config = config
        self._credentials: service_account.Credentials | None = None
        self._cred_lock = asyncio.Lock()

    def _load_credentials(self) -> service_account.Credentials:
        if self._config.service_account_json:
            raw = self._config.service_account_json
            if not raw.lstrip().startswith("{"):
                raw = base64.b64decode(raw).decode("utf-8")
            info = json.loads(raw)
            return service_account.Credentials.from_service_account_info(info, scopes=CALENDAR_SCOPES)
        if self._config.service_account_file:
            return service_account.Credentials.from_service_account_file(
                self._config.service_account_file,
                scopes=CALENDAR_SCOPES,
            )
        raise SchedulingError("Google Calendar credentials are not configured.", 503)

    async def _get_access_token(self) -> str:
        async with self._cred_lock:
            if self._credentials is None:
                self._credentials = self._load_credentials()
            if not self._credentials.valid or not self._credentials.token:
                await asyncio.to_thread(self._credentials.refresh, GoogleAuthRequest())
            return str(self._credentials.token)

    async def get_busy_intervals(
        self,
        time_min: datetime,
        time_max: datetime,
    ) -> list[tuple[datetime, datetime]]:
        token = await self._get_access_token()
        calendar_ids = [self._config.interviews_calendar_id]
        if (
            self._config.personal_calendar_id
            and self._config.personal_calendar_id != self._config.interviews_calendar_id
        ):
            calendar_ids.append(self._config.personal_calendar_id)

        payload = {
            "timeMin": time_min.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "timeMax": time_max.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "timeZone": self._config.timezone_name,
            "items": [{"id": cid} for cid in calendar_ids],
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                FREEBUSY_URL,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        if resp.status_code >= 400:
            log.error("Google freeBusy error %s: %s", resp.status_code, resp.text[:400])
            raise SchedulingError("Unable to check calendar availability right now. Please try again shortly.", 502)

        data = resp.json()
        calendars = data.get("calendars", {})
        busy: list[tuple[datetime, datetime]] = []
        for cid in calendar_ids:
            cal_info = calendars.get(cid, {})
            if cal_info.get("errors"):
                log.error("Google freeBusy calendar error for %s: %s", cid, cal_info["errors"])
                raise SchedulingError(
                    "Calendar availability check failed. Please email Ronny directly instead.",
                    502,
                )
            for item in cal_info.get("busy", []):
                busy.append((_parse_iso(item["start"]), _parse_iso(item["end"])))
        return busy

    async def create_interview_event(
        self,
        *,
        booking_id: str,
        start: datetime,
        end: datetime,
        name: str,
        email: str,
        company: str,
        role: str,
    ) -> dict:
        token = await self._get_access_token()
        cal_id = quote(self._config.interviews_calendar_id, safe="")
        url = EVENTS_URL_TEMPLATE.format(calendar_id=cal_id)

        summary = f"Interview: {name} ({company})" if company else f"Interview: {name}"
        lines = [
            f"Visitor: {name}",
            f"Email: {email}",
        ]
        if company:
            lines.append(f"Company: {company}")
        if role:
            lines.append(f"Role / Topic: {role}")
        lines.append(f"Booking ID: {booking_id}")
        lines.append("Booked via ronnykraitman.com AI agent (email verified).")

        body = {
            "summary": summary,
            "description": "\n".join(lines),
            "start": {"dateTime": start.isoformat(), "timeZone": self._config.timezone_name},
            "end": {"dateTime": end.isoformat(), "timeZone": self._config.timezone_name},
            "extendedProperties": {
                "private": {
                    "bookingId": booking_id,
                    "source": "ronnykraitman-agent",
                }
            },
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json=body,
            )
        if resp.status_code >= 400:
            log.error("Google Calendar insert error %s: %s", resp.status_code, resp.text[:400])
            raise SchedulingError("Could not save the interview to the calendar. Please try again.", 502)
        return resp.json()


def _ics_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def build_ics(
    *,
    booking_id: str,
    start: datetime,
    end: datetime,
    summary: str,
    description: str,
    organizer_email: str,
    host_name: str,
) -> str:
    """Build a standard RFC 5545 .ics calendar invite."""
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dtstart = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dtend = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Ronny Kraitman//Interview Scheduler//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{booking_id}@ronnykraitman.com",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART:{dtstart}",
        f"DTEND:{dtend}",
        f"SUMMARY:{_ics_escape(summary)}",
        f"DESCRIPTION:{_ics_escape(description)}",
        f"ORGANIZER;CN={_ics_escape(host_name)}:mailto:{organizer_email}",
        "STATUS:CONFIRMED",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _format_israel_slot(start: datetime, end: datetime, tz: ZoneInfo) -> str:
    s = start.astimezone(tz)
    e = end.astimezone(tz)
    return f"{s.strftime('%A, %b %d, %Y')} · {s.strftime('%H:%M')}–{e.strftime('%H:%M')} ({tz.key})"


class GmailMailer:
    """Sends confirmation & notification emails via Gmail SMTP (SSL port 465 + App Password)."""

    def __init__(self, config: ScheduleConfig) -> None:
        self._config = config

    def _send_sync(self, msg: EmailMessage) -> None:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
            smtp.login(self._config.gmail_user, self._config.gmail_app_password)
            smtp.send_message(msg)

    async def send(self, msg: EmailMessage) -> None:
        if not self._config.email_configured:
            raise SchedulingError("Email delivery is not configured yet.", 503)
        try:
            await asyncio.to_thread(self._send_sync, msg)
        except Exception as exc:
            log.exception("Gmail SMTP send failed")
            raise SchedulingError("Could not send the confirmation email. Please try again.", 502) from exc

    async def send_verification_email(
        self,
        *,
        to_email: str,
        name: str,
        company: str,
        role: str,
        start: datetime,
        end: datetime,
        confirm_url: str,
    ) -> None:
        slot_label = _format_israel_slot(start, end, self._config.tz)
        safe_name = html.escape(name)
        safe_slot = html.escape(slot_label)
        safe_url = html.escape(confirm_url, quote=True)
        safe_company = html.escape(company)
        safe_role = html.escape(role)

        msg = EmailMessage()
        msg["Subject"] = f"Confirm your 30-min interview with {self._config.host_name}"
        msg["From"] = f"{self._config.host_name} <{self._config.gmail_user}>"
        msg["To"] = to_email

        plain = (
            f"Hi {name},\n\n"
            f"Please confirm your 30-minute interview request with {self._config.host_name}:\n\n"
            f"  When: {slot_label}\n"
            f"  Company: {company}\n"
            + (f"  Topic / Role: {role}\n" if role else "")
            + f"\nClick this link within 30 minutes to lock in your slot:\n{confirm_url}\n\n"
            f"If you didn't request this, you can safely ignore this email.\n"
        )
        html_body = f"""<!doctype html>
<html><body style="font-family:Inter,system-ui,-apple-system,sans-serif;background:#050c19;color:#e6efff;padding:28px;">
  <div style="max-width:520px;margin:0 auto;background:#0b172d;border:1px solid #223b66;border-radius:16px;padding:24px;">
    <p style="margin:0 0 8px;color:#38e1ff;font-size:13px;font-family:monospace;">ronnykraitman.com · interview scheduler</p>
    <h2 style="margin:0 0 14px;color:#ffffff;font-size:20px;">Confirm your interview slot</h2>
    <p style="margin:0 0 16px;color:#cfe0fb;line-height:1.5;">Hi {safe_name}, click the button below within 30 minutes to confirm your 30-minute chat with {html.escape(self._config.host_name)}:</p>
    <div style="background:#061022;border:1px solid #1d355d;border-radius:12px;padding:14px 16px;margin:0 0 20px;font-size:14px;line-height:1.6;">
      <div><strong style="color:#fff;">When:</strong> {safe_slot}</div>
      <div><strong style="color:#fff;">Company:</strong> {safe_company}</div>
      {f'<div><strong style="color:#fff;">Role / Topic:</strong> {safe_role}</div>' if safe_role else ''}
    </div>
    <a href="{safe_url}" style="display:inline-block;padding:12px 22px;border-radius:10px;background:#38e1ff;color:#050c19;font-weight:700;text-decoration:none;font-size:14px;">Confirm Interview Slot</a>
    <p style="margin:18px 0 0;font-size:12px;color:#8399ba;">Didn't request this? Ignore this email — nothing has been added to any calendar yet.</p>
  </div>
</body></html>"""
        msg.set_content(plain)
        msg.add_alternative(html_body, subtype="html")
        await self.send(msg)

    async def send_confirmed_emails(
        self,
        *,
        booking_id: str,
        to_email: str,
        name: str,
        company: str,
        role: str,
        start: datetime,
        end: datetime,
    ) -> None:
        slot_label = _format_israel_slot(start, end, self._config.tz)
        ics_summary = f"Interview: {name} & {self._config.host_name}"
        ics_desc = (
            f"30-minute interview between {name} ({company}) and {self._config.host_name}."
            + (f"\nTopic / Role: {role}" if role else "")
            + f"\nRonny will follow up with a video call link before the meeting."
        )
        ics_content = build_ics(
            booking_id=booking_id,
            start=start,
            end=end,
            summary=ics_summary,
            description=ics_desc,
            organizer_email=self._config.notify_email,
            host_name=self._config.host_name,
        )

        # 1) Confirmation + .ics attachment to visitor
        visitor_msg = EmailMessage()
        visitor_msg["Subject"] = f"Confirmed: Interview with {self._config.host_name} ({slot_label})"
        visitor_msg["From"] = f"{self._config.host_name} <{self._config.gmail_user}>"
        visitor_msg["To"] = to_email
        visitor_msg["Reply-To"] = self._config.notify_email
        visitor_msg.set_content(
            f"Hi {name},\n\n"
            f"Your 30-minute interview with {self._config.host_name} is confirmed!\n\n"
            f"  When: {slot_label}\n"
            f"  Company: {company}\n"
            + (f"  Role / Topic: {role}\n" if role else "")
            + "\nA calendar file (.ics) is attached. Ronny will follow up shortly with the meeting link.\n"
            "Need to reschedule? Just reply directly to this email.\n"
        )
        visitor_msg.add_attachment(
            ics_content.encode("utf-8"),
            maintype="text",
            subtype="calendar",
            filename="interview-ronny-kraitman.ics",
        )

        # 2) Notification to Ronny (with Reply-To set to visitor)
        host_msg = EmailMessage()
        host_msg["Subject"] = f"New Confirmed Interview: {name} ({company}) — {slot_label}"
        host_msg["From"] = f"Ronny AI Scheduler <{self._config.gmail_user}>"
        host_msg["To"] = self._config.notify_email
        host_msg["Reply-To"] = to_email
        host_msg.set_content(
            f"A new interview was confirmed and added to your Interviews calendar:\n\n"
            f"  Name: {name}\n"
            f"  Email: {to_email}\n"
            f"  Company: {company}\n"
            + (f"  Role / Topic: {role}\n" if role else "")
            + f"  When: {slot_label}\n"
            f"  Booking ID: {booking_id}\n\n"
            "Reply directly to this email to send them your Google Meet / Zoom link.\n"
        )

        await asyncio.gather(self.send(visitor_msg), self.send(host_msg))


class InterviewScheduler:
    """Orchestrates slot lookup, anti-spam verification, and confirmed Google Calendar booking."""

    def __init__(
        self,
        config: ScheduleConfig,
        calendar_client: GoogleCalendarClient | None = None,
        mailer: GmailMailer | None = None,
        token_store: OpaqueTokenStore | None = None,
    ) -> None:
        self.config = config
        self.calendar = calendar_client or GoogleCalendarClient(config)
        self.mailer = mailer or GmailMailer(config)
        self.tokens = token_store or OpaqueTokenStore(config.db_path)
        self.limiter = SlidingWindowLimiter()
        self._slots_cache: tuple[float, list[tuple[datetime, datetime]]] | None = None
        self._booking_lock = asyncio.Lock()

    async def get_public_slots(self, client_ip: str, now: datetime | None = None) -> dict:
        if not self.config.calendar_configured:
            raise SchedulingError(
                "Interview scheduling is being set up — please email ronnykraitman@gmail.com directly for now.",
                503,
            )
        if not self.limiter.check(f"slots:{client_ip}", limit=15, window_seconds=600):
            raise SchedulingError("Too many availability checks. Please wait a few minutes and try again.", 429)

        current = now or datetime.now(timezone.utc)
        now_mono = monotonic_time.monotonic()
        if now is None and self._slots_cache and now_mono < self._slots_cache[0]:
            slots = self._slots_cache[1]
        else:
            time_min = current + MIN_LEAD_TIME
            time_max = current + timedelta(days=LOOKAHEAD_DAYS)
            busy = await self.calendar.get_busy_intervals(time_min, time_max)
            slots = compute_available_slots(
                current,
                busy,
                self.config.tz,
                max_slots=MAX_RETURNED_SLOTS,
                seed=self.config.signing_secret,
            )
            if now is None:
                self._slots_cache = (now_mono + SLOTS_CACHE_TTL_SECONDS, slots)

        items = []
        for start, end in slots:
            token = self.tokens.issue(
                "slot",
                {"s": start.isoformat(), "e": end.isoformat()},
                SLOT_TOKEN_TTL_SECONDS,
            )
            items.append(
                {
                    "token": token,
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "duration_minutes": int(SLOT_DURATION.total_seconds() // 60),
                }
            )
        return {
            "timezone": self.config.timezone_name,
            "slots": items,
        }

    async def request_booking(
        self,
        *,
        client_ip: str,
        base_url: str,
        slot_token: str,
        name: str,
        email: str,
        company: str,
        role: str = "",
        honeypot: str = "",
    ) -> dict:
        if not self.config.is_ready:
            raise SchedulingError(
                "Interview scheduling is not fully configured yet. Please email ronnykraitman@gmail.com directly.",
                503,
            )

        # Silently pretend success if a bot filled the hidden honeypot field
        if honeypot.strip():
            log.info("Honeypot triggered from %s", client_ip)
            return {
                "status": "verification_sent",
                "message": "Check your inbox — we sent a confirmation link to lock in your slot.",
            }

        if not self.limiter.check(f"req_ip:{client_ip}", limit=4, window_seconds=3600):
            raise SchedulingError("Too many booking requests from this network. Please try again later.", 429)

        clean_name = " ".join(name.split()).strip()
        clean_email = email.strip().lower()
        clean_company = " ".join(company.split()).strip()
        clean_role = " ".join(role.split()).strip()

        if not (2 <= len(clean_name) <= 80):
            raise SchedulingError("Please enter your name (2–80 characters).", 400)
        if "\r" in clean_email or "\n" in clean_email or len(clean_email) > 120 or not EMAIL_RE.match(clean_email):
            raise SchedulingError("Please enter a valid email address.", 400)
        if not (1 <= len(clean_company) <= 80):
            raise SchedulingError("Please enter your company or organization name.", 400)
        if len(clean_role) > 160:
            raise SchedulingError("Please keep the role/topic note under 160 characters.", 400)

        if not self.limiter.check(f"req_email:{clean_email}", limit=3, window_seconds=86400):
            raise SchedulingError("We already sent confirmation emails to this address today. Check your inbox or spam folder.", 429)

        slot_data, _ = self.tokens.lookup(slot_token, expected_purpose="slot")
        start = _parse_iso(slot_data["s"])
        end = _parse_iso(slot_data["e"])

        # Re-check availability before sending email so visitors don't verify an already-taken slot
        busy = await self.calendar.get_busy_intervals(start - timedelta(minutes=1), end + timedelta(minutes=1))
        if _overlaps(start, end, busy):
            self._slots_cache = None
            raise SchedulingError("That slot was just taken. Please pick another available slot.", 409)

        booking_id = secrets.token_urlsafe(12)
        confirm_token = self.tokens.issue(
            "confirm",
            {
                "id": booking_id,
                "s": start.isoformat(),
                "e": end.isoformat(),
                "n": clean_name,
                "m": clean_email,
                "c": clean_company,
                "r": clean_role,
            },
            CONFIRM_TOKEN_TTL_SECONDS,
        )

        origin = self.config.public_base_url or base_url.rstrip("/")
        confirm_url = f"{origin}/interview/confirm?token={quote(confirm_token, safe='')}"

        await self.mailer.send_verification_email(
            to_email=clean_email,
            name=clean_name,
            company=clean_company,
            role=clean_role,
            start=start,
            end=end,
            confirm_url=confirm_url,
        )
        return {
            "status": "verification_sent",
            "message": f"Confirmation link sent to {clean_email}. Click it within 30 minutes to lock in your slot.",
        }

    def inspect_confirmation_token(self, token: str) -> dict:
        """Validate a confirmation token for GET preview without mutating state."""
        data, already_confirmed = self.tokens.lookup(token, expected_purpose="confirm")
        start = _parse_iso(data["s"])
        end = _parse_iso(data["e"])
        return {
            "booking_id": data["id"],
            "name": data["n"],
            "email": data["m"],
            "company": data["c"],
            "role": data.get("r", ""),
            "start": start,
            "end": end,
            "slot_label": _format_israel_slot(start, end, self.config.tz),
            "already_confirmed": already_confirmed,
        }

    async def confirm_booking(self, token: str) -> dict:
        """Execute the booking on POST after verifying the email token and re-checking conflicts."""
        if not self.config.is_ready:
            raise SchedulingError("Interview scheduling is currently unavailable.", 503)

        async with self._booking_lock:
            info = self.inspect_confirmation_token(token)
            if info["already_confirmed"]:
                return {**info, "status": "already_confirmed"}

            booking_id = info["booking_id"]
            start: datetime = info["start"]
            end: datetime = info["end"]

            busy = await self.calendar.get_busy_intervals(start - timedelta(minutes=1), end + timedelta(minutes=1))
            if _overlaps(start, end, busy):
                self._slots_cache = None
                raise SchedulingError(
                    "Someone else booked this slot before it was confirmed. Please return to the chat and pick another slot.",
                    409,
                )

            await self.calendar.create_interview_event(
                booking_id=booking_id,
                start=start,
                end=end,
                name=info["name"],
                email=info["email"],
                company=info["company"],
                role=info["role"],
            )
            self._slots_cache = None
            self.tokens.mark_confirmed(token)

        try:
            await self.mailer.send_confirmed_emails(
                booking_id=booking_id,
                to_email=info["email"],
                name=info["name"],
                company=info["company"],
                role=info["role"],
                start=start,
                end=end,
            )
        except SchedulingError:
            # Event is already safely on the calendar; log and still show confirmation to user
            log.exception("Failed sending post-confirmation emails for booking %s", booking_id)

        return {**info, "status": "confirmed"}

    def build_ics_for_token(self, token: str) -> str:
        info = self.inspect_confirmation_token(token)
        return build_ics(
            booking_id=info["booking_id"],
            start=info["start"],
            end=info["end"],
            summary=f"Interview: {info['name']} & {self.config.host_name}",
            description=(
                f"30-minute interview between {info['name']} ({info['company']}) and {self.config.host_name}."
                + (f"\nTopic / Role: {info['role']}" if info["role"] else "")
            ),
            organizer_email=self.config.notify_email,
            host_name=self.config.host_name,
        )
