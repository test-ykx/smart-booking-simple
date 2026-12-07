import hmac
import json
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from .db import FLAG, active_schedule, available_slots, campus_today, connect, initialize

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "bookings.db"
Clock = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Role = Literal["teacher", "academic_admin"]
Mode = Literal["off", "canary", "all"]


class BookingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    venue_id: int
    date: date
    start: Clock
    end: Clock
    title: ShortText
    organizer: ShortText
    priority: Literal["normal", "urgent"] = "normal"
    confirmation_token: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    preempt_reason: Reason | None = None

    @model_validator(mode="after")
    def check_interval(self):
        if self.start >= self.end:
            raise ValueError("结束时间必须晚于开始时间。")
        return self


class FeatureFlag(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ENABLE_URGENT_PREEMPT: Mode


def require_venue(connection, venue_id):
    if not connection.execute("SELECT 1 FROM venues WHERE id = ?", (venue_id,)).fetchone():
        raise HTTPException(404, "场地不存在。")


def booking_info(row):
    booking = dict(row)
    del booking["demo_key"]
    return booking


def create_app(db_path: Path = DEFAULT_DB):
    db_path = Path(db_path)
    confirmation_secret = secrets.token_bytes(32)

    @asynccontextmanager
    async def lifespan(app):
        initialize(db_path)
        yield

    app = FastAPI(title="高校会议室/实训室智能预约系统 V1.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        interval_error = any(error["loc"] == ("body",) and error["type"] == "value_error" for error in exc.errors())
        message = "结束时间必须晚于开始时间。" if interval_error else "提交内容无效，请检查场地、日期、时间和必填项。"
        return JSONResponse(status_code=422, content={"detail": message})

    @app.get("/api/venues")
    def list_venues():
        with connect(db_path) as connection:
            venues = connection.execute("SELECT * FROM venues ORDER BY id").fetchall()
        return {"today": campus_today().isoformat(), "venues": [dict(venue) for venue in venues]}

    @app.get("/api/venues/{venue_id}/bookings")
    def list_bookings(venue_id: int, date: date | None = None):
        day = (date or campus_today()).isoformat()
        with connect(db_path) as connection:
            require_venue(connection, venue_id)
            bookings = connection.execute(
                "SELECT * FROM bookings WHERE venue_id = ? AND date = ? ORDER BY start, end, id",
                (venue_id, day),
            ).fetchall()
        return {"date": day, "bookings": [booking_info(row) for row in bookings]}

    @app.get("/api/feature-flags", response_model=FeatureFlag)
    def get_flags():
        with connect(db_path) as connection:
            mode = connection.execute("SELECT mode FROM feature_flags WHERE name = ?", (FLAG,)).fetchone()["mode"]
        return {FLAG: mode}

    @app.post("/api/feature-flags", response_model=FeatureFlag)
    def set_flags(flags: FeatureFlag):
        with connect(db_path, write=True) as connection:
            connection.execute("UPDATE feature_flags SET mode = ? WHERE name = ?", (flags.ENABLE_URGENT_PREEMPT, FLAG))
        return flags

    @app.post("/api/bookings", status_code=201)
    def create_booking(booking: BookingRequest, x_demo_role: Annotated[Role, Header()] = "teacher"):
        day = booking.date.isoformat()
        urgent = booking.priority == "urgent"
        with connect(db_path, write=True) as connection:
            if urgent:
                mode = connection.execute("SELECT mode FROM feature_flags WHERE name = ?", (FLAG,)).fetchone()["mode"]
                if mode == "off" or (mode == "canary" and x_demo_role != "academic_admin"):
                    raise HTTPException(403, "当前操作人不能提交高优先级预约，请检查功能开关。")

            require_venue(connection, booking.venue_id)
            schedule = active_schedule(connection, booking.venue_id, day)
            conflicts = [row for row in schedule if booking.start <= row["end"] and row["start"] < booking.end]
            if conflicts or booking.confirmation_token:
                detail = {
                    "code": "booking_conflict",
                    "message": "预约时段与现有预约冲突，请选择其他时间。",
                    "conflicts": [booking_info(row) for row in conflicts],
                    "suggestions": available_slots(schedule, booking.start, booking.end),
                }
                if not urgent or any(row["priority"] == "urgent" for row in conflicts):
                    if urgent:
                        detail["message"] = "该时段已有高优先级预约，不能抢占，请选择其他时间。"
                    raise HTTPException(409, detail)

                payload = booking.model_dump(mode="json", exclude={"confirmation_token", "preempt_reason"})
                fingerprint = json.dumps([payload, x_demo_role, [row["id"] for row in conflicts]], sort_keys=True)
                token = hmac.digest(confirmation_secret, fingerprint.encode(), "sha256").hex()
                if not conflicts:
                    detail.update(code="schedule_changed", message="排期已变化，请查看最新排期后重新提交。")
                    raise HTTPException(409, detail)
                if not booking.preempt_reason or not hmac.compare_digest(booking.confirmation_token or "", token):
                    detail.update(
                        code="confirmation_required",
                        message="请核对受影响的预约，填写抢占原因后确认。",
                        confirmation_token=token,
                    )
                    raise HTTPException(409, detail)

            new_booking = connection.execute(
                """INSERT INTO bookings (venue_id, date, start, end, title, organizer, priority)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   RETURNING *""",
                (booking.venue_id, day, booking.start, booking.end, booking.title, booking.organizer, booking.priority),
            ).fetchone()
            connection.executemany(
                "UPDATE bookings SET status = 'preempted', preempt_reason = ?, preempted_by = ? WHERE id = ?",
                [(booking.preempt_reason, new_booking["id"], row["id"]) for row in conflicts],
            )
        return booking_info(new_booking)

    @app.post("/api/bookings/{booking_id}/cancel")
    def cancel_booking(booking_id: int):
        with connect(db_path, write=True) as connection:
            booking = connection.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not booking:
                raise HTTPException(404, "预约不存在。")
            if booking["status"] == "preempted":
                raise HTTPException(409, "预约已被抢占，保留原有记录。")
            if booking["status"] == "active":
                booking = connection.execute(
                    "UPDATE bookings SET status = 'cancelled' WHERE id = ? RETURNING *", (booking_id,)
                ).fetchone()
        return booking_info(booking)

    app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True), name="frontend")
    return app
