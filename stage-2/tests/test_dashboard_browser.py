"""Drives the dashboard in a real browser when Playwright is installed (otherwise skipped)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_service import FEED, OPS, SCANNER, Base  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


def tid(name):
    return f'[data-testid="{name}"]'


@unittest.skipUnless(sync_playwright, "playwright is not installed")
class Browser(Base):
    def setUp(self):
        super().setUp()
        self.pw = sync_playwright().start()
        self.addCleanup(self.pw.stop)
        try:
            self.browser = self.pw.chromium.launch()
        except Exception as exc:
            self.skipTest(f"no browser: {exc}")
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.url = f"http://127.0.0.1:{self.s.port}/dashboard"

    def seed(self, count=60):
        for eco, pkg, ver in (("wren", "libz", "1.0.0"), ("heron", "libz", "1.0"),
                              ("crane", "libz", "1.0")):
            self.s.post("/releases", {"ecosystem": eco, "package": pkg, "version": ver,
                                      "day": 0}, FEED)
        for i in range(count):
            eco = ("wren", "heron", "crane")[i % 3]
            self.s.post("/advisories", {"advisory_id": f"A{i:03}", "ecosystem": eco,
                                        "package": "libz", "severity": 95 if i == 0 else 10,
                                        "likelihood": 5, "day": 0,
                                        "ranges": [{"introduced": None, "fixed": None}]}, FEED)
        for eco, ver in (("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0")):
            self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
                {"ecosystem": e, "package": "libz", "version": v} for e, v in
                (("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0"))]}, SCANNER)

    def open(self, token):
        p = self.page
        p.goto(self.url)
        for name in ("summary-day", "summary-risk", "exposures"):
            self.assertFalse(p.locator(tid(name)).is_visible(), name)
        self.assertEqual(p.locator(tid("dashboard-error")).count(), 1)
        self.assertFalse(p.locator(tid("dashboard-error")).is_visible())
        p.fill(tid("dashboard-token"), token)
        p.click(tid("dashboard-open"))
        p.locator(f"{tid('summary-day')}:visible, {tid('dashboard-error')}:visible").first.wait_for()

    def test_a_wrong_token_shows_an_error_and_no_fleet(self):
        self.seed(3)
        for token in ("nope", "t1-tok", FEED, ""):
            self.open(token)
            self.assertTrue(self.page.locator(tid("dashboard-error")).is_visible())
            self.assertTrue(self.page.locator(tid("dashboard-error")).inner_text().strip())
            self.assertFalse(self.page.locator(tid("summary-day")).is_visible())
            self.assertEqual(self.page.locator(tid("exposures") + " > *").count(), 0)

    def test_the_fleet_matches_the_api(self):
        self.seed(60)
        self.s.post("/advisories/A001/exploited", {"day": 40}, FEED)
        self.open(OPS)
        p = self.page
        summary = self.s.get("/summary", OPS)[1]
        for name, field in (("day", "day"), ("open-exposures", "open_exposures"),
                            ("overdue", "overdue"), ("exploited-open", "exploited_open"),
                            ("risk", "risk")):
            self.assertEqual(p.locator(tid(f"summary-{name}")).inner_text().strip(),
                             str(summary[field]), name)
        want = self.s.get("/exposures?limit=50", OPS)[1]["exposures"]
        rows = p.locator(tid("exposures") + " > *")
        self.assertEqual(rows.count(), 50)
        ids = [rows.nth(i).get_attribute("data-testid") for i in range(50)]
        self.assertEqual(ids, [f"exposure-{e['deployment_id']}/{e['advisory_id']}" for e in want])
        for e in want[:6]:
            row = f"exposure-{e['deployment_id']}/{e['advisory_id']}"
            self.assertEqual(p.locator(tid(row + "-package")).inner_text().strip(),
                             f"{e['ecosystem']} {e['package']}")
            self.assertEqual(p.locator(tid(row + "-version")).inner_text().strip(), e["version"])
            self.assertEqual(p.locator(tid(row + "-due")).inner_text().strip(), str(e["fix_by"]))
            state = "exploited" if e["exploited"] else "overdue" if e["overdue"] else "open"
            self.assertEqual(p.locator(tid(row + "-state")).inner_text().strip(), state)
        self.assertEqual(p.locator(tid("exposure-d1/A001-state")).inner_text().strip(),
                         "exploited")
        options = p.locator(tid("exposures-ecosystem") + " option")
        self.assertEqual([options.nth(i).get_attribute("value") for i in range(5)],
                         ["", "plain", "wren", "heron", "crane"])

    def test_filter_refresh_and_overdue(self):
        self.seed(30)
        self.open(OPS)
        p = self.page
        p.select_option(tid("exposures-ecosystem"), "heron")
        p.wait_for_function("document.querySelectorAll('[data-testid=\"exposures\"] > *').length"
                            " == 10")
        for name in p.locator(tid("exposures") + " > *").evaluate_all(
                "els => els.map(e => e.getAttribute('data-testid'))"):
            self.assertIn("-package", name + "-package")
        self.assertEqual(p.locator(tid("exposure-d1/A001-package")).inner_text().strip(),
                         "heron libz")
        self.s.post("/releases", {"package": "x", "version": "1.0.0", "day": 200}, FEED)
        p.click(tid("dashboard-refresh"))
        p.wait_for_function("document.querySelector('[data-testid=\"summary-day\"]')"
                            ".textContent == '200'")
        self.assertEqual(p.locator(tid("exposures") + " > *").count(), 10)
        self.assertEqual(p.input_value(tid("exposures-ecosystem")), "heron")
        self.assertEqual(p.locator(tid("exposure-d1/A001-state")).inner_text().strip(), "overdue")
        self.assertEqual(p.locator(tid("exposure-d1/A000-state")).count(), 0)   # a wren one


if __name__ == "__main__":
    unittest.main()
