import os
import socket
from datetime import date, timedelta
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app


@pytest.fixture
def demo_server(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(tmp_path / "e2e.db"), log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "临时预约服务未正常启动"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "临时预约服务未正常关闭"


def test_demo_booking_journey(demo_server):
    headed = os.environ.get("DEMO_HEADED") == "1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not headed, slow_mo=600 if headed else 0)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(demo_server)
            venues = page.locator("#venues .venue")
            expect(venues).to_have_count(4)
            expect(venues).to_contain_text(["行政楼301会议室", "AI实训室A", "学术报告厅", "创新研讨室"])
            venues.get_by_text("创新研讨室", exact=True).click()
            expect(page.locator("#schedule-heading")).to_contain_text("创新研讨室")

            date_input = page.get_by_label("排期日期")
            tomorrow = date.fromisoformat(date_input.input_value()) + timedelta(days=1)
            date_input.fill(tomorrow.isoformat())
            page.get_by_label("预约事由").fill("项目结题讨论")
            page.get_by_label("预约人或单位").fill("创新中心")
            page.get_by_role("button", name="提交预约").click()
            feedback = page.locator("#booking-feedback")
            expect(feedback).to_contain_text("预约已创建")
            booking = page.get_by_role("listitem").filter(has_text="项目结题讨论")
            expect(booking).to_contain_text("进行中")

            page.get_by_label("预约事由").fill("重叠时段讨论")
            page.get_by_role("button", name="提交预约").click()
            expect(feedback).to_contain_text("预约时段与现有预约冲突")
            expect(feedback).to_contain_text("项目结题讨论")
            suggestion = page.get_by_role("button", name="采纳改期建议", exact=False).first
            expect(suggestion).to_be_visible()
            suggestion.click()
            expect(feedback).to_contain_text("已采纳")

            page.get_by_role("button", name="取消预约：项目结题讨论").click()
            expect(feedback).to_contain_text("原时段已释放")
            expect(booking).to_contain_text("已取消")
        finally:
            browser.close()
