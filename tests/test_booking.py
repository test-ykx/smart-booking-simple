from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import FLAG, campus_today

DAY = (campus_today() + timedelta(days=1)).isoformat()
ADMIN = {"X-Demo-Role": "academic_admin"}
BOOKING = {
    "venue_id": 1,
    "date": DAY,
    "start": "10:00",
    "end": "11:00",
    "title": "课程项目讨论",
    "organizer": "计算机学院",
}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "bookings.db")) as test_client:
        yield test_client


def book(client, *, headers=None, **changes):
    return client.post("/api/bookings", json={**BOOKING, **changes}, headers=headers)


def schedule(client, venue_id=1, day=DAY):
    response = client.get(f"/api/venues/{venue_id}/bookings", params={"date": day})
    assert response.status_code == 200
    return response.json()["bookings"]


def set_mode(client, mode):
    response = client.post("/api/feature-flags", json={FLAG: mode})
    assert response.status_code == 200
    assert response.json() == {FLAG: mode}


def test_startup_seeds_venues_and_today_twice_without_duplicates(tmp_path):
    path = tmp_path / "bookings.db"
    with TestClient(create_app(path)) as first:
        result = first.get("/api/venues").json()
        assert [venue["name"] for venue in result["venues"]] == [
            "行政楼301会议室", "AI实训室A", "学术报告厅", "创新研讨室",
        ]
        today = result["today"]
        ids = [
            booking["id"] for venue_id in range(1, 5) for booking in schedule(first, venue_id, today)
        ]
        assert len(ids) == 2
        assert first.post(f"/api/bookings/{ids[0]}/cancel").status_code == 200
        set_mode(first, "canary")

    with TestClient(create_app(path)) as restarted:
        bookings = [
            booking for venue_id in range(1, 5) for booking in schedule(restarted, venue_id, today)
        ]
        assert [booking["id"] for booking in bookings] == ids
        assert bookings[0]["status"] == "cancelled"
        assert restarted.get("/api/feature-flags").json() == {FLAG: "canary"}


def test_creates_and_lists_normal_booking_for_only_its_venue_and_day(client):
    response = book(client)
    assert response.status_code == 201
    booking = response.json()
    assert all(booking[key] == value for key, value in BOOKING.items())
    assert booking["priority"] == "normal"
    assert booking["status"] == "active"
    assert schedule(client) == [booking]
    assert schedule(client, venue_id=2) == []
    assert schedule(client, day=(campus_today() + timedelta(days=2)).isoformat()) == []


def test_adjacent_bookings_do_not_conflict(client):
    assert book(client).status_code == 201
    assert book(client, start="09:00", end="10:00").status_code == 201
    assert book(client, start="11:00", end="12:00").status_code == 201


def test_overlapping_booking_returns_originals_and_available_same_day_suggestions(client):
    created = [
        book(client, start=start, end=end).json()
        for start, end in (("09:00", "10:00"), ("10:00", "11:00"), ("11:30", "12:30"))
    ]
    response = book(client, start="09:30", end="10:30")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "booking_conflict"
    assert detail["conflicts"] == created[:2]
    assert len(detail["suggestions"]) == 3
    for slot in detail["suggestions"]:
        assert "00:00" <= slot["start"] < slot["end"] <= "23:59"
        start_hour, start_minute = map(int, slot["start"].split(":"))
        end_hour, end_minute = map(int, slot["end"].split(":"))
        assert (end_hour - start_hour) * 60 + end_minute - start_minute == 60
        assert all(slot["end"] <= row["start"] or row["end"] <= slot["start"] for row in created)
    assert book(client, **detail["suggestions"][0]).status_code == 201


def test_returns_no_suggestions_when_day_is_full(client):
    assert book(client, start="00:00", end="23:59").status_code == 201
    response = book(client)
    assert response.status_code == 409
    assert response.json()["detail"]["suggestions"] == []


def test_cancellation_keeps_record_and_releases_time(client):
    booking_id = book(client).json()["id"]
    for _ in range(2):
        response = client.post(f"/api/bookings/{booking_id}/cancel")
        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"
    assert book(client).status_code == 201
    assert {row["status"] for row in schedule(client)} == {"cancelled", "active"}


def test_concurrent_bookings_allow_only_one_winner(client):
    barrier = Barrier(2, timeout=5)

    def submit(title):
        barrier.wait()
        return book(client, title=title)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(submit, ("教师甲预约", "教师乙预约")))
    assert sorted(response.status_code for response in responses) == [201, 409]
    winner = next(response.json() for response in responses if response.status_code == 201)
    loser = next(response.json() for response in responses if response.status_code == 409)
    assert loser["detail"]["conflicts"] == [winner]
    assert schedule(client) == [winner]


def test_urgent_flag_defaults_off_and_blocks_administrator(client):
    assert client.get("/api/feature-flags").json() == {FLAG: "off"}
    assert book(client, headers=ADMIN, priority="urgent").status_code == 403
    assert schedule(client) == []


def test_canary_blocks_teacher(client):
    set_mode(client, "canary")
    assert book(client, priority="urgent").status_code == 403


def test_canary_allows_academic_administrator(client):
    set_mode(client, "canary")
    response = book(client, headers=ADMIN, priority="urgent")
    assert response.status_code == 201
    assert response.json()["priority"] == "urgent"


def test_all_allows_teacher(client):
    set_mode(client, "all")
    assert book(client, headers={"X-Demo-Role": "teacher"}, priority="urgent").status_code == 201


def test_urgent_conflict_requires_server_confirmation_and_a_reason(client):
    normal = book(client).json()
    set_mode(client, "all")
    response = book(client, priority="urgent", preempt_reason="校级评审")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "confirmation_required"
    assert detail["conflicts"] == [normal]
    assert book(client, priority="urgent", confirmation_token=detail["confirmation_token"]).status_code == 409
    assert schedule(client) == [normal]


def test_urgent_booking_preempts_multiple_and_preserves_reason_and_links(client):
    originals = [book(client).json(), book(client, start="11:00", end="12:00").json()]
    set_mode(client, "all")
    requested = {"priority": "urgent", "start": "10:30", "end": "11:30", "title": "校级评审会"}
    preview = book(client, **requested)
    assert preview.status_code == 409
    detail = preview.json()["detail"]
    assert detail["conflicts"] == originals
    response = book(client, **requested, confirmation_token=detail["confirmation_token"], preempt_reason="校级评审")
    assert response.status_code == 201
    urgent = response.json()
    rows = {row["id"]: row for row in schedule(client)}
    assert rows[urgent["id"]]["status"] == "active"
    for original in originals:
        row = rows[original["id"]]
        assert row["title"] == original["title"]
        assert row["status"] == "preempted"
        assert row["preempt_reason"] == "校级评审"
        assert row["preempted_by"] == urgent["id"]
    assert client.post(f"/api/bookings/{originals[0]['id']}/cancel").status_code == 409
    assert book(client, start="10:00", end="10:30").status_code == 201


def test_changed_conflict_list_requires_fresh_confirmation(client):
    first = book(client).json()
    set_mode(client, "all")
    requested = {"priority": "urgent", "start": "10:30", "end": "11:30"}
    token = book(client, **requested).json()["detail"]["confirmation_token"]
    second = book(client, start="11:00", end="12:00").json()
    response = book(client, **requested, confirmation_token=token, preempt_reason="校级评审")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "confirmation_required"
    assert detail["conflicts"] == [first, second]
    assert detail["confirmation_token"] != token
    assert schedule(client) == [first, second]


def test_stale_confirmation_with_cancelled_conflict_requires_resubmission(client):
    normal = book(client).json()
    set_mode(client, "all")
    token = book(client, priority="urgent").json()["detail"]["confirmation_token"]
    assert client.post(f"/api/bookings/{normal['id']}/cancel").status_code == 200
    response = book(client, priority="urgent", confirmation_token=token, preempt_reason="校级评审")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "schedule_changed"
    assert book(client, priority="urgent").status_code == 201


def test_urgent_bookings_cannot_preempt_each_other(client):
    set_mode(client, "all")
    first = book(client, priority="urgent").json()
    response = book(client, priority="urgent", start="10:30", end="11:30")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["conflicts"] == [first]
    assert "不能抢占" in detail["message"]
    assert "confirmation_token" not in detail


def test_switching_off_immediately_blocks_even_pending_confirmation(client):
    original = book(client).json()
    set_mode(client, "all")
    token = book(client, priority="urgent").json()["detail"]["confirmation_token"]
    set_mode(client, "off")
    assert book(client, priority="urgent", confirmation_token=token, preempt_reason="校级评审").status_code == 403
    assert book(client, priority="urgent", start="11:00", end="12:00").status_code == 403
    assert schedule(client) == [original]


def test_invalid_interval_is_rejected(client):
    assert book(client, start="11:00", end="10:00").status_code == 422
    assert book(client, start="24:00").status_code == 422
    assert schedule(client) == []
