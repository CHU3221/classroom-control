"""Optional end-to-end Chromium UI test, using disposable storage and a real server.
Install Playwright and Chromium (or set CHROMIUM_PATH), then python tests/browser.py.
"""
import os
from tempfile import TemporaryDirectory
from playwright.sync_api import sync_playwright, expect
from common import Instance, OLD_PASSWORD

with TemporaryDirectory() as data:
    instance = Instance(data)
    instance.start()
    try:
        with sync_playwright() as p:
            options = {"headless": True, "args": ["--no-sandbox"]}
            if os.getenv("CHROMIUM_PATH"):
                options["executable_path"] = os.environ["CHROMIUM_PATH"]
            browser = p.chromium.launch(**options)
            page = browser.new_page(viewport={"width": 1360, "height": 850})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(instance.base)
            page.fill("#login-user", "admin")
            page.fill("#login-password", OLD_PASSWORD)
            page.click("#login button")
            expect(page.locator("#manager")).to_be_visible()
            page.click('[data-tab="server"]')
            page.click("#group-add")
            page.get_by_label("그룹 이름").fill("class1")
            page.locator("#modal").get_by_role("button", name="추가", exact=True).click()
            expect(page.locator("#server-groups")).to_contain_text("class1")
            page.locator("#server-groups").get_by_role("button", name="토큰 확인").click()
            page.get_by_label("관리자 비밀번호").fill(OLD_PASSWORD)
            page.locator("#modal").get_by_role("button", name="토큰 확인").click()
            expect(page.locator(".token-value")).to_be_visible()
            assert len(page.locator(".token-value").inner_text()) == 64
            page.locator("#modal").get_by_role("button", name="숨기기").click()
            expect(page.locator(".token-value")).to_have_text("토큰이 숨겨졌습니다.")
            page.locator("#modal-close").click()
            page.click('[data-tab="categories"]')
            page.click("#add-category")
            page.get_by_label("카테고리 이름").fill("게임")
            page.get_by_label("프로그램 (한 줄에 하나)").fill("game.exe")
            expect(page.locator("#savebar")).to_be_visible()
            page.click("#save")
            expect(page.locator("#savebar")).to_be_hidden()
            page.click('[data-tab="overview"]')
            page.click("#add-event")
            dialog = page.locator("#modal")
            dialog.get_by_label("일정 이름").fill("수업 A")
            dialog.get_by_role("button", name="목", exact=True).click()
            dialog.get_by_label("시작").fill("1400")
            dialog.get_by_label("종료").fill("1600")
            dialog.get_by_role("button", name="게임", exact=True).click()
            dialog.get_by_role("button", name="class1", exact=True).click()
            dialog.get_by_role("button", name="완료").click()
            expect(page.locator(".event")).to_contain_text("수업 A")
            page.click("#save")
            expect(page.locator("#savebar")).to_be_hidden()
            page.locator(".event").click()
            dialog.get_by_label("종료").fill("1300")
            dialog.get_by_role("button", name="완료").click()
            expect(page.locator("#modal-message")).to_be_visible()
            dialog.get_by_label("종료").fill("1700")
            dialog.get_by_role("button", name="완료").click()
            expect(page.locator(".event")).to_contain_text("17:00")
            page.click("#discard")
            expect(page.locator(".event")).to_contain_text("16:00")
            page.locator("#allow-groups").get_by_role("button", name="class1").click()
            page.locator("#allow-buttons").get_by_role("button", name="10분 휴식").click()
            expect(page.locator("#active-allow")).to_be_visible()
            page.locator("#automatic").check()
            page.click("#stop")
            expect(page.locator("#automatic")).not_to_be_checked()
            expect(page.locator("#active-allow")).to_be_visible()
            j=page.request.get(instance.base+"/api/admin/settings").json()
            assert not j["settings"]["automatic_enabled"]
            assert len(j["settings"]["weekly_schedule"]) == 1
            assert j["settings"]["allow_override"]["group_ids"] == [j["server"]["groups"][0]["id"]]
            page.set_viewport_size({"width": 390, "height": 844})
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            assert page.locator("header.top").bounding_box()["y"] >= -1
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            browser.close()
            print("PASS: browser login, group/token, category, event editing, dirty/discard, allowance, global OPEN, mobile layout")
    finally:
        instance.stop()
