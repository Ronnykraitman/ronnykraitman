"""Ronny Kraitman - AI chat web server.

Run from the repo root:
    uvicorn --app-dir src server:app --host 0.0.0.0 --port 8000
"""
import html
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from resume_agent import RESUME_PDF, RonnykAgent
from scheduling import InterviewScheduler, ScheduleConfig, SchedulingError

SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
WEB_DIR = SRC_DIR / "web"
MEDIA_DIR = SRC_DIR / "media"
PUBLIC_DIR = ROOT_DIR / "public"
NO_CACHE = {"Cache-Control": "no-cache"}  # browsers may keep files, but must revalidate before using them

MAX_MESSAGES = 20          # conversation window sent to the model
MAX_MESSAGE_CHARS = 2000   # per-message cap, keeps prompts (and costs) bounded

log = logging.getLogger("ronnyk")
agent: RonnykAgent | None = None
scheduler: InterviewScheduler | None = None


@asynccontextmanager
async def lifespan(_app: Starlette):
    global agent, scheduler
    agent = RonnykAgent()
    agent.create_an_agent()
    scheduler = InterviewScheduler(ScheduleConfig.from_env(ROOT_DIR))
    yield


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _sanitize(raw, last_role: str = "user") -> list[dict[str, str]] | None:
    if not isinstance(raw, list) or not raw:
        return None
    clean = []
    for m in raw[-MAX_MESSAGES:]:
        if not isinstance(m, dict):
            return None
        role, content = m.get("role"), m.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        clean.append({"role": role, "content": content[:MAX_MESSAGE_CHARS]})
    if not clean or clean[-1]["role"] != last_role:
        return None
    return clean


async def index(_request: Request):
    return FileResponse(WEB_DIR / "index.html", headers=NO_CACHE)


class RevalidatedStaticFiles(StaticFiles):
    """Always revalidate (cheap 304 via ETag) so a deploy never pairs new API responses with stale JS/CSS."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(NO_CACHE)
        return response


async def resume(_request: Request):
    return FileResponse(
        RESUME_PDF,
        media_type="application/pdf",
        filename="Ronny_Kraitman_Resume.pdf",
        content_disposition_type="attachment",
    )


async def health(_request: Request):
    return JSONResponse({
        "status": "ok",
        "model": agent.model_name if agent else None,
        "scheduling_ready": scheduler.config.is_ready if scheduler else False,
    })


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _render_confirm_page(title: str, body_html: str, status_code: int = 200) -> HTMLResponse:
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} · Ronny Kraitman</title>
  <meta name="theme-color" content="#06101f">
  <style>
    :root {{ color-scheme: dark; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100dvh; display: grid; place-items: center; padding: 24px;
      background: radial-gradient(circle at top, #0d1d3a 0%, #050c19 70%);
      color: #e6efff; font: 400 15px/1.6 Inter, system-ui, -apple-system, sans-serif;
    }}
    .card {{
      width: min(480px, 100%); padding: 28px; border-radius: 20px;
      background: rgba(8, 18, 36, 0.86); border: 1px solid rgba(120, 190, 255, 0.24);
      box-shadow: 0 24px 70px -18px rgba(0, 0, 0, 0.8);
    }}
    .eyebrow {{ font: 500 12px ui-monospace, Menlo, monospace; color: #38e1ff; margin: 0 0 8px; }}
    h1 {{ margin: 0 0 12px; font-size: 22px; line-height: 1.25; color: #fff; }}
    p {{ margin: 0 0 14px; color: #b7c9e6; }}
    .details {{
      background: rgba(3, 9, 20, 0.7); border: 1px solid rgba(120, 170, 255, 0.16);
      border-radius: 12px; padding: 14px 16px; margin: 16px 0 22px; font-size: 14px;
    }}
    .details div {{ margin: 4px 0; }}
    .details strong {{ color: #fff; }}
    .actions {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
    .btn {{
      display: inline-flex; align-items: center; justify-content: center; gap: 8px;
      padding: 12px 20px; min-height: 44px; border-radius: 12px; border: 0; cursor: pointer;
      font: 600 14px Inter, system-ui, sans-serif; text-decoration: none;
      color: #050c19; background: linear-gradient(120deg, #38e1ff, #3b82f6 55%, #8b7bff);
    }}
    .btn--ghost {{
      color: #cfe0fb; background: transparent; border: 1px solid rgba(120, 190, 255, 0.28);
    }}
    .btn:focus-visible {{ outline: 2px solid #38e1ff; outline-offset: 3px; }}
  </style>
</head>
<body>
  <main class="card">
    <p class="eyebrow">ronnykraitman.com · interview scheduler</p>
    {body_html}
  </main>
</body>
</html>"""
    return HTMLResponse(
        page,
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def interview_slots(request: Request):
    if not scheduler:
        return JSONResponse({"error": "Scheduler is initializing."}, status_code=503)
    try:
        data = await scheduler.get_public_slots(_client_ip(request))
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
    except SchedulingError as err:
        return JSONResponse({"error": err.message}, status_code=err.status_code)


async def interview_request(request: Request):
    if not scheduler:
        return JSONResponse({"error": "Scheduler is initializing."}, status_code=503)
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Invalid request payload."}, status_code=400)

    try:
        result = await scheduler.request_booking(
            client_ip=_client_ip(request),
            base_url=str(request.base_url),
            slot_token=str(body.get("slot_token", "")),
            name=str(body.get("name", "")),
            email=str(body.get("email", "")),
            company=str(body.get("company", "")),
            role=str(body.get("role", "")),
            honeypot=str(body.get("website", "")),
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except SchedulingError as err:
        return JSONResponse({"error": err.message}, status_code=err.status_code)


async def interview_confirm_get(request: Request):
    if not scheduler:
        return _render_confirm_page("Unavailable", "<h1>Scheduler unavailable</h1><p>Please try again shortly.</p>", 503)
    token = request.query_params.get("token", "")
    try:
        info = scheduler.inspect_confirmation_token(token)
    except SchedulingError as err:
        return _render_confirm_page(
            "Link invalid",
            f"<h1>Unable to confirm</h1><p>{html.escape(err.message)}</p>"
            f'<div class="actions"><a class="btn btn--ghost" href="/">Back to ronnykraitman.com</a></div>',
            status_code=err.status_code,
        )

    if info["already_confirmed"]:
        ics_url = f"/interview/ics?token={quote(token, safe='')}"
        return _render_confirm_page(
            "Already Confirmed",
            f"<h1>You're all set!</h1>"
            f"<p>This interview is already confirmed on Ronny's calendar.</p>"
            f'<div class="details">'
            f'<div><strong>When:</strong> {html.escape(info["slot_label"])}</div>'
            f'<div><strong>Name:</strong> {html.escape(info["name"])} ({html.escape(info["company"])})</div>'
            f"</div>"
            f'<div class="actions">'
            f'<a class="btn" href="{ics_url}">Download .ics Invite</a>'
            f'<a class="btn btn--ghost" href="/">Back to site</a>'
            f"</div>",
        )

    role_row = f'<div><strong>Role / Topic:</strong> {html.escape(info["role"])}</div>' if info["role"] else ""
    return _render_confirm_page(
        "Confirm Interview",
        f"<h1>Confirm your 30-min interview</h1>"
        f"<p>Click below to lock in your slot on Ronny Kraitman's calendar.</p>"
        f'<div class="details">'
        f'<div><strong>When:</strong> {html.escape(info["slot_label"])}</div>'
        f'<div><strong>Name:</strong> {html.escape(info["name"])}</div>'
        f'<div><strong>Email:</strong> {html.escape(info["email"])}</div>'
        f'<div><strong>Company:</strong> {html.escape(info["company"])}</div>'
        f"{role_row}"
        f"</div>"
        f'<form method="POST" action="/interview/confirm">'
        f'<input type="hidden" name="token" value="{html.escape(token, quote=True)}">'
        f'<div class="actions">'
        f'<button class="btn" type="submit">Confirm Interview</button>'
        f'<a class="btn btn--ghost" href="/">Cancel</a>'
        f"</div>"
        f"</form>",
    )


async def interview_confirm_post(request: Request):
    if not scheduler:
        return _render_confirm_page("Unavailable", "<h1>Scheduler unavailable</h1><p>Please try again shortly.</p>", 503)
    form = await request.form()
    token = str(form.get("token", ""))
    try:
        result = await scheduler.confirm_booking(token)
    except SchedulingError as err:
        return _render_confirm_page(
            "Could not confirm",
            f"<h1>Could not confirm slot</h1><p>{html.escape(err.message)}</p>"
            f'<div class="actions"><a class="btn" href="/">Pick another slot</a></div>',
            status_code=err.status_code,
        )

    ics_url = f"/interview/ics?token={quote(token, safe='')}"
    role_row = f'<div><strong>Role / Topic:</strong> {html.escape(result["role"])}</div>' if result["role"] else ""
    return _render_confirm_page(
        "Interview Confirmed",
        f"<h1>Interview confirmed!</h1>"
        f"<p>Your slot is booked on Ronny's calendar. A confirmation email with an .ics invite is on its way to "
        f"<strong>{html.escape(result['email'])}</strong>, and Ronny will follow up with the meeting link.</p>"
        f'<div class="details">'
        f'<div><strong>When:</strong> {html.escape(result["slot_label"])}</div>'
        f'<div><strong>Name:</strong> {html.escape(result["name"])} ({html.escape(result["company"])})</div>'
        f"{role_row}"
        f"</div>"
        f'<div class="actions">'
        f'<a class="btn" href="{ics_url}">Download .ics Invite</a>'
        f'<a class="btn btn--ghost" href="/">Back to ronnykraitman.com</a>'
        f"</div>",
    )


async def interview_ics(request: Request):
    if not scheduler:
        return JSONResponse({"error": "Scheduler unavailable"}, status_code=503)
    token = request.query_params.get("token", "")
    try:
        ics = scheduler.build_ics_for_token(token)
    except SchedulingError as err:
        return JSONResponse({"error": err.message}, status_code=err.status_code)
    return Response(
        content=ics,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="interview-ronny-kraitman.ics"',
            "Cache-Control": "no-store",
        },
    )


async def chat(request: Request):
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "invalid json"}, status_code=400)

    messages = _sanitize(body.get("messages") if isinstance(body, dict) else None)
    if messages is None:
        return JSONResponse({"error": "messages must end with a user message"}, status_code=400)

    async def event_stream():
        started = time.perf_counter()
        first_token_at = None
        chars = 0
        yield _sse({"type": "start", "model": agent.model_name})
        try:
            async for event in agent.stream(messages):
                if event["type"] == "delta":
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    chars += len(event["text"])
                yield _sse(event)
        except Exception:  # noqa: BLE001 - surface a friendly error to the client
            log.exception("agent stream failed")
            yield _sse({"type": "error", "message": "My neurons hit a timeout. Mind trying again?"})
        end = time.perf_counter()
        yield _sse({
            "type": "done",
            "latency_ms": round((end - started) * 1000),
            "ttft_ms": round(((first_token_at or end) - started) * 1000),
            "chars": chars,
        })

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def suggestions(request: Request):
    """Context-aware follow-up questions, fetched by the client after each answer finishes."""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "invalid json"}, status_code=400)

    messages = _sanitize(body.get("messages") if isinstance(body, dict) else None, last_role="assistant")
    if messages is None:
        return JSONResponse({"error": "messages must end with an assistant message"}, status_code=400)

    try:
        questions = await agent.suggest_followups(messages)
    except Exception:  # noqa: BLE001 - suggestions are a nice-to-have; never break the chat
        log.exception("follow-up suggestions failed")
        questions = []
    return JSONResponse({"questions": questions})


app = Starlette(
    lifespan=lifespan,
    routes=[
        Route("/", index),
        Route("/resume", resume),
        Route("/api/health", health),
        Route("/api/chat", chat, methods=["POST"]),
        Route("/api/suggestions", suggestions, methods=["POST"]),
        Route("/api/interview/slots", interview_slots, methods=["GET"]),
        Route("/api/interview/request", interview_request, methods=["POST"]),
        Route("/interview/confirm", interview_confirm_get, methods=["GET"]),
        Route("/interview/confirm", interview_confirm_post, methods=["POST"]),
        Route("/interview/ics", interview_ics, methods=["GET"]),
        Mount("/static", RevalidatedStaticFiles(directory=WEB_DIR), name="static"),
        Mount("/media", StaticFiles(directory=MEDIA_DIR), name="media"),
        # keeps the existing https://ronnykraitman.com/public/my_resume.pdf link alive
        Mount("/public", StaticFiles(directory=PUBLIC_DIR), name="public"),
    ],
)
