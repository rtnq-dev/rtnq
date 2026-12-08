"""Real Chromium browser tests for local RTNQ Studio (development only)."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from playwright.sync_api import sync_playwright, expect
from rtnq import App, model, require
from rtnq.studio import Studio


STAMP = datetime(2026, 11, 29, tzinfo=timezone.utc)
SECTIONS = (
    ("overview", "Overview"), ("history", "Timeline Explorer"),
    ("models", "Model Inspector"), ("actions", "Actions"),
    ("replay", "Replay"), ("scenario", "Scenario"),
    ("correction", "Correction"), ("schedules", "Scheduler"),
    ("diagnostics", "Diagnostics"),
)


def make_app(database=None, seed=True):
    app = App("Browser test", database=database, clock=lambda: STAMP)
    Item = model("Item", price=10, stock=5, revenue=0, name="Laptop")
    app.register(Item)

    @app.action("sell", "1")
    def sell(ctx, item_id, count=1):
        item = ctx.get(Item, item_id)
        require(0 < count <= item.stock, "Invalid count")
        item.stock -= count
        item.revenue += item.price * count
        return item.price * count

    if seed:
        item = app.create(Item)
        app.run("sell", "1", item_id=item.id)
    else:
        item, = app.all(Item)
    return app, item


@contextmanager
def server_for(app, **permissions):
    studio = Studio(app, **permissions)
    with studio.web.server(port=0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("Studio server did not stop")


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.context.set_default_timeout(10000)
        self.addCleanup(self.context.close)
        self.errors = []
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def new_page(self, url):
        page = self.context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(url)
        self.ready(page)
        return page

    def ready(self, page):
        expect(page.locator("#status")).to_have_text("", timeout=10000)

    def click(self, page, selector):
        page.locator(selector).click()
        self.ready(page)

    def navigate(self, page, section):
        self.click(page, "#nav-" + section)
        expect(page.locator("#" + section)).to_be_visible()
        expect(page.locator("#nav-" + section)).to_have_attribute("aria-current", "page")

    def test_all_sections_readonly_and_responsive(self):
        app, item = make_app()
        with server_for(app) as url:
            page = self.new_page(url)
            expect(page.locator("#metrics")).to_contain_text("R2")
            expect(page.locator(".studio-modes")).to_have_count(0)
            for section, subtitle in (("history", "Live execution"), ("replay", "Replay execution"),
                                      ("scenario", "Simulated execution"), ("correction", "Corrective execution")):
                expect(page.locator("#nav-" + section + " .nav-mode")).to_have_text(subtitle)
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                for section, title in SECTIONS:
                    with self.subTest(width=width, section=section):
                        self.navigate(page, section)
                        expect(page.locator("#heading")).to_have_text(title)
                        self.assertTrue(page.evaluate(
                            "() => document.documentElement.scrollWidth <= innerWidth + 2"),
                            f"Document overflow: {width}, {section}")
            self.navigate(page, "replay")
            expect(page.locator("#replayVerify")).to_be_disabled()
            self.navigate(page, "scenario")
            expect(page.locator("#scenarioNew")).to_be_disabled()
            self.navigate(page, "correction")
            expect(page.locator("#correctionPreview")).to_be_disabled()
            self.navigate(page, "schedules")
            for selector in ("#schedulerPreview", "#schedulerAdd", "#schedulerRun"):
                expect(page.locator(selector)).to_be_disabled()
            page.locator("#nav-history").focus()
            page.keyboard.press("Enter")
            self.ready(page)
            expect(page.locator("#history")).to_be_visible()
            self.assertEqual(app.timeline.revision, 2)
            self.assertEqual(item.stock, 4)

    def test_mixed_snapshot_index_from_timeline(self):
        app, item = make_app()
        Customer = model("Customer", name="Ada", email="ada@example.test")
        app.register(Customer)
        app.create(Customer)
        with server_for(app) as url:
            page = self.new_page(url)
            self.navigate(page, "models")
            page.locator("#modelFilter").select_option("Item")
            expect(page.locator("#records th")).to_contain_text(["Status", "price", "stock", "revenue", "name", "Record"])
            page.locator("#stateSearch").fill("no matching record")
            self.click(page, "#stateLoad")
            self.navigate(page, "history")
            expect(page.locator("#revisionDetail")).to_contain_text("Recorded revision R3")
            page.locator("#revisionDetail").get_by_role("button", name="Open snapshot").click()
            expect(page.locator("#revisionLabel")).to_have_text("R3")
            expect(page.locator("#modelFilter")).to_have_value("")
            expect(page.locator("#stateSearch")).to_have_value("")
            expect(page.locator("#records th")).to_have_text(
                ["Status", "Model", "Record summary", "Changed fields", "Details"])
            expect(page.locator("#records")).to_contain_text("Laptop")
            expect(page.locator("#records")).to_contain_text("Ada")
            page.locator("#records").get_by_role("button", name="Details").first.click()
            expect(page.locator("#recordDialog")).to_be_visible()
            expect(page.locator("#recordFields")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#recordDialog")).not_to_be_visible()
            page.locator("#records").get_by_role("button", name="Item", exact=True).click()
            expect(page.locator("#modelFilter")).to_have_value("Item")
            expect(page.locator("#records th")).to_contain_text(["Status", "price", "stock", "revenue", "name", "Record"])

    def test_action_registry_filters_and_versions(self):
        app, item = make_app()

        @app.action("sell", "2")
        def sell_v2(ctx, item_id, count=1):
            return count

        @app.action("inspect_item", "1")
        def inspect_item(ctx, item_id):
            return item_id

        with self.assertRaises(Exception):
            app.run("sell", "1", item_id=item.id, count=999)
        with server_for(app) as url:
            page = self.new_page(url)
            self.navigate(page, "actions")
            expect(page.locator("#actionTable tbody tr")).to_have_count(2)
            expect(page.locator("#actionMetrics")).to_contain_text("Retained failures")
            self.click(page, '#actionTable button[data-action="sell"]')
            expect(page.locator("#actionHistory tbody tr")).to_have_count(2)
            expect(page.locator("#actionHistory")).to_contain_text("Committed")
            expect(page.locator("#actionHistory")).to_contain_text("Failed")
            expect(page.locator("#actionDetail")).to_contain_text("Version 1")
            page.locator("#actionOutcome").select_option("failure")
            self.ready(page)
            expect(page.locator("#actionHistory tbody tr")).to_have_count(1)
            page.locator("#actionHistory").get_by_role("button", name="Details").click()
            expect(page.locator("#actionExecutionDialog")).to_be_visible()
            page.keyboard.press("Escape")
            self.click(page, "#actionReset")
            page.locator("#actionMulti").check()
            self.ready(page)
            expect(page.locator("#actionTable tbody tr")).to_have_count(1)
            expect(page.locator("#actionTable")).to_contain_text("sell")
            self.click(page, "#actionReset")
            page.locator("#actionVersion").select_option("2")
            self.ready(page)
            expect(page.locator("#actionTable tbody tr")).to_have_count(1)
            expect(page.locator("#actionPage")).to_have_text("0 executions")
            self.click(page, "#actionReset")
            page.locator("#actionSearch").fill("inspect_item")
            expect(page.locator("#actionTable tbody tr")).to_have_count(1)
            expect(page.locator("#actionDetail")).to_contain_text("inspect_item")
            self.ready(page)
            self.click(page, "#actionReset")
            expect(page.locator("#actionTable tbody tr")).to_have_count(2)
            self.assertEqual(app.timeline.revision, 2)

    def test_timeline_model_detail_and_replay(self):
        app, item = make_app()
        with server_for(app, enable_replay=True) as url:
            page = self.new_page(url)
            self.navigate(page, "history")
            page.locator("#jump").fill("2")
            self.click(page, "#inspect")
            expect(page.locator("#revisionDetail")).to_contain_text("Recorded revision R2")
            self.navigate(page, "models")
            page.locator("#stateRev").fill("1")
            self.click(page, "#stateLoad")
            expect(page.locator("#revisionLabel")).to_have_text("R1")
            table_width = page.locator("#records").bounding_box()["width"]
            page.locator("#records").get_by_role("button", name="Details").first.click()
            expect(page.locator("#recordDialog")).to_be_visible()
            expect(page.locator("#recordDetail")).to_contain_text(item.id)
            page.locator("#recordDialogDone").click()
            expect(page.locator("#recordDialog")).not_to_be_visible()
            self.assertAlmostEqual(page.locator("#records").bounding_box()["width"],
                                   table_width, delta=2)
            self.navigate(page, "actions")
            expect(page.locator("#actionTable")).to_contain_text("sell")
            self.navigate(page, "replay")
            expect(page.locator("#replayMetrics")).to_contain_text("Selected revision")
            expect(page.locator("#replayHistory")).to_contain_text("action:sell")
            expect(page.locator("#replayActual")).to_contain_text("Not executed yet")
            self.click(page, "#replayVerify")
            expect(page.locator("#replayOutcome")).to_contain_text("Verified")
            expect(page.locator("#replayChecks span")).to_have_count(3)
            expect(page.locator("#replayActual")).to_contain_text("Return value")
            expect(page.locator("#replayOriginal .replay-result-value")).to_have_text("10")
            expect(page.locator("#replayActual .replay-result-value")).to_have_text("10")
            self.assertEqual(app.timeline.revision, 2)
            self.navigate(page, "diagnostics")
            page.locator("#logMode").select_option("REPLAY")
            self.click(page, "#logFilter")
            expect(page.locator("#logTable")).to_contain_text("REPLAY")
            expect(page.locator("#logMetrics")).to_contain_text("Succeeded")
            page.locator("#logTable").get_by_role("button", name="Details").first.click()
            expect(page.locator("#logDialog")).to_be_visible()
            expect(page.locator("#logEvents .diag-event").first).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#logDialog")).not_to_be_visible()
            self.assertEqual(app.timeline.revision, 2)

    def test_scenario_discard_stale_tab_and_apply(self):
        app, item = make_app()
        with server_for(app, enable_scenarios=True, allow_apply=True) as url:
            page = self.new_page(url)
            self.navigate(page, "scenario")
            self.click(page, "#scenarioNew")
            page.locator("#scenarioAdvanced").check()
            page.locator("#scenarioArgs").fill("{")
            page.locator("#scenarioRun").click()
            expect(page.locator("#status")).to_have_text("Arguments must be valid JSON")
            page.locator("#scenarioArgs").fill(json.dumps({"item_id": item.id, "count": 2}))
            self.click(page, "#scenarioRun")
            expect(page.locator("#scenarioStatus")).to_contain_text("Scenario S1")
            expect(page.locator("#scenarioKpis")).to_contain_text("S1")
            expect(page.locator("#scenarioRecords th")).to_have_text(["Model", "Record summary", "Details"])
            page.locator("#scenarioRecords").get_by_role("button", name="Details").first.click()
            expect(page.locator("#scenarioDialog")).to_be_visible()
            expect(page.locator("#scenarioModalFields")).to_contain_text("stock")
            page.keyboard.press("Escape")
            expect(page.locator("#scenarioDialog")).not_to_be_visible()
            page.locator("#scenarioHistory").get_by_role("button", name="Details").first.click()
            expect(page.locator("#scenarioDialogTitle")).to_have_text("Simulated action details")
            page.locator("#scenarioDialogClose").click()
            expect(page.locator("#scenarioDialog")).not_to_be_visible()
            self.assertEqual(item.stock, 4)
            stale = self.new_page(url)
            self.navigate(stale, "scenario")
            self.click(page, "#scenarioDiscard")
            stale.locator("#scenarioDiscard").click()
            expect(stale.locator("#status")).to_have_text("Scenario changed or closed; refresh Studio")
            self.click(stale, "#refresh")
            expect(stale.locator("#scenarioStatus")).to_contain_text("No active scenario")
            self.click(page, "#scenarioNew")
            page.locator("#scenarioAdvanced").check()
            page.locator("#scenarioArgs").fill(json.dumps({"item_id": item.id, "count": 2}))
            self.click(page, "#scenarioRun")
            self.click(page, "#scenarioApply")
            expect(page.locator("#scenarioStatus")).to_contain_text("Applied. Live revision R3")
            self.assertEqual(item.stock, 2)
            self.assertEqual(app.timeline.revision, 3)

    def test_correction_preview_and_apply(self):
        app, item = make_app()
        with server_for(app, enable_corrections=True, allow_apply=True) as url:
            page = self.new_page(url)
            self.navigate(page, "correction")
            page.locator("#correctionRev").fill("1")
            self.click(page, "#correctionLoad")
            expect(page.locator("#correctionKpis")).to_contain_text("Target revision")
            expect(page.locator("#correctionKpis .metric")).to_have_text(["R2", "R1", "1", "—"])
            page.locator("#correctionField").select_option("price")
            expect(page.locator("#correctionOld")).to_have_text("10")
            page.locator("#correctionValue").fill("20")
            page.locator("#correctionActor").fill("Test operator")
            page.locator("#correctionReason").fill("Synthetic correction")
            self.click(page, "#correctionPreview")
            expect(page.locator("#correctionResults")).to_be_visible()
            expect(page.locator("#correctionEditor")).not_to_be_visible()
            expect(page.locator("#correctionKpis .metric")).to_have_text(["R2", "R1", "1", "1"])
            expect(page.locator("#correctionSteps")).to_contain_text("20")
            self.assertEqual(item.revenue, 10)
            self.click(page, "#correctionApply")
            expect(page.locator("#correctionStatus")).to_contain_text("Correction applied · R3")
            self.assertEqual(item.revenue, 20)
            self.assertEqual(item.price, 20)
            self.assertEqual(app.timeline.revision, 3)

    def test_scheduler_preview_and_execution(self):
        app, item = make_app()
        with server_for(app, enable_scheduler=True, allow_apply=True) as url:
            page = self.new_page(url)
            self.navigate(page, "schedules")
            page.locator("#schedulerAdvanced").check()
            page.locator("#schedulerArgs").fill(json.dumps({"item_id": item.id, "count": 1}))
            page.locator("#schedulerDelay").fill("0")
            page.locator("#schedulerRepeat").select_option("once")
            self.click(page, "#schedulerAdd")
            expect(page.locator("#scheduleTable")).to_contain_text("Due now")
            expect(page.locator("#schedulerMetrics .metric")).to_have_text(["1", "1", "0", "0"])
            page.locator("#scheduleTable").get_by_role("button", name="Details").click()
            expect(page.locator("#schedulerDialog")).to_be_visible()
            expect(page.locator("#schedulerDialogBody")).to_contain_text("sell")
            page.keyboard.press("Escape")
            expect(page.locator("#schedulerDialog")).not_to_be_visible()
            page.locator("#schedulerFilter").select_option("completed")
            expect(page.locator("#schedulerCount")).to_have_text("0 of 1 schedules")
            self.click(page, "#schedulerReset")
            expect(page.locator("#schedulerCount")).to_have_text("1 of 1 schedules")
            self.click(page, "#schedulerPreview")
            expect(page.locator("#schedulerPreviewResult")).to_be_visible()
            expect(page.locator("#schedulerPreviewSummary")).to_contain_text("Live R3 unchanged")
            self.assertEqual(item.stock, 4)
            self.click(page, "#schedulerRun")
            expect(page.locator("#schedulerLiveResult")).to_contain_text("1 occurrences executed")
            self.assertEqual(item.stock, 3)
            self.assertEqual(app.timeline.revision, 4)

    def test_existing_database_inspection_preserves_history(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "store.sqlite3"
            first, _ = make_app(database)
            history = first.timeline.history()
            app, _ = make_app(database, seed=False)
            with server_for(app) as url:
                page = self.new_page(url)
                self.navigate(page, "history")
                self.navigate(page, "models")
                expect(page.locator("#records")).to_contain_text("Laptop")
            self.assertEqual(app.timeline.history(), history)
            reopened, _ = make_app(database, seed=False)
            self.assertEqual(reopened.timeline.history(), history)


if __name__ == "__main__":
    unittest.main(verbosity=2)
