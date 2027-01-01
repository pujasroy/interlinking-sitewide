"""
test_site_run.py - a whole website (site_run.py), offline: a small made-up site, fake Jev, no OpenAI.
    python3 -m unittest test_site_run
"""
import csv
import io
import json
import os
import tempfile
import threading
import time
import unittest

os.environ["ENGINE_DATA"] = tempfile.mkdtemp()
os.environ["DEMO_MOCK"] = "1"
import _paths  # noqa: E402,F401
import jev_client  # noqa: E402
from llm_proposer import AccountError  # noqa: E402
import server  # noqa: E402
import site_pages  # noqa: E402
import site_run  # noqa: E402
import sitemap_source  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TITLES = ["Content refresh checklist", "Content decay explained", "Keyword research basics", "Anchor text guide"]
FILLER = "This paragraph gives the reader some background and explains why the work matters for a growing site. "


def slug(t):
    return t.lower().replace(" ", "-")


def html(title, paras):
    return (f"<html><head><title>{title}</title></head><body><nav><a href='/blog/'>Blog</a> <a href='/services/'>Services</a></nav>"
            f"<article><h1>{title}</h1>{''.join(f'<p>{p}</p>' for p in paras)}</article></body></html>")


def make_site(host):
    b = f"https://{host}"
    pages = {f"{b}/blog/{slug(t)}/": html(t, [FILLER * 2] + [f"Our notes on {o.lower()} are useful here. {FILLER}" for o in TITLES if o != t])
             for t in TITLES}
    pages[f"{b}/services/"] = html("Services", [f"We help with keyword research basics and more. {FILLER * 5}"])
    pages[f"{b}/hello/"] = html("Hello", ["Hi."])
    pages[f"{b}/gone/"] = None
    return pages


class SiteRunTest(unittest.TestCase):
    n = 0

    def setUp(self):
        SiteRunTest.n += 1
        self.host = f"site{self.n}.example"
        self.base = f"https://{self.host}"
        self.pages = make_site(self.host)
        self.fetched = []
        self.saved = (sitemap_source.fetch, site_pages._fetch, server._live_address, site_run.CONFIRM_PAGES,
                      server.SITE_ENGINE.link_page)
        sitemap_source.fetch = site_pages._fetch = self.fetch
        server._live_address = lambda u: u
        self.sitemap = True
        self.api = TestClient(server.app)

    def tearDown(self):
        (sitemap_source.fetch, site_pages._fetch, server._live_address, site_run.CONFIRM_PAGES,
         server.SITE_ENGINE.link_page) = self.saved

    def fetch(self, url, timeout=20):
        self.fetched.append(url)
        if url.endswith("/sitemap.xml") and self.sitemap:
            return "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in self.pages) + "</urlset>"
        if "/wp-json/" in url:
            return self.wordpress(url)
        page = self.pages.get(url) or (self.pages.get(url.rstrip("/") + "/"))
        if page is None:
            raise OSError("404")
        return page

    wp = None                      # {type: [urls]} for a WordPress site

    def wordpress(self, url):
        if self.wp is None:
            raise OSError("404")
        if url.endswith("/types"):
            return json.dumps({t: {"slug": t, "rest_base": t} for t in [*self.wp, "wp_block", "elementor_library"]})
        base = url.split("/wp/v2/")[1].split("?")[0]
        self.assertIn(base, self.wp, "an internal type was read")
        if "&page=1&" not in url:
            raise OSError("400")
        return json.dumps([{"link": u} for u in self.wp[base]])

    def wait(self, sid, *status):
        for _ in range(600):
            s = self.api.get(f"/api/sites/{sid}").json()
            if s["status"] in status:
                return s
            time.sleep(0.05)
        self.fail(f"still {s['status']}: {s['stage']}")

    def begin(self, url=None):
        r = self.api.post("/api/sites", json={"url": url or self.host})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["id"]

    def rows(self, s):
        return {r["url"].replace(self.base, ""): r for r in s["rows"]}

    def test_every_page_gets_suggestions(self):
        sid = self.begin(f"https://www.{self.host}/blog/anything")
        self.assertEqual(sid, self.host)
        s = self.wait(sid, "done", "error", "stopped")
        self.assertEqual((s["status"], s["error"]), ("done", ""))
        rows = self.rows(s)
        self.assertEqual(len(rows), 7)
        for t in TITLES:
            self.assertEqual(rows[f"/blog/{slug(t)}/"]["status"], "done")
            self.assertGreater(rows[f"/blog/{slug(t)}/"]["links"], 0, t)
        self.assertEqual(rows["/services/"]["status"], "done")             # a static page is linked too
        self.assertGreater(rows["/services/"]["links"], 0)
        self.assertEqual(rows["/hello/"]["status"], "skipped")
        self.assertEqual(rows["/gone/"]["status"], "failed")
        self.assertEqual(sum(r["links"] for r in rows.values()), sum(r["incoming"] for r in rows.values()))
        # one page: each suggestion shows its words inside the paragraph, and the link is in the HTML
        p = self.api.get(f"/api/sites/{sid}/pages/{rows['/services/']['id']}").json()
        g = next(x for x in p["suggestions"] if "keyword-research" in x["url"])
        self.assertIn("We help with", g["context"]["before"])
        self.assertIn(g["anchor"], g["paragraph"])
        self.assertIn(f'href="{g["url"]}"', p["after_html_clean"])
        # only news is sent
        self.assertEqual(self.api.get(f"/api/sites/{sid}?since={s['rev']}").json()["rows"], [])
        # the CSV has one line per suggestion
        r = self.api.get(f"/api/sites/{sid}/suggestions.csv")
        lines = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(len(lines) - 1, s["totals"]["suggestions"])
        self.assertIn(sid, [x["id"] for x in self.api.get("/api/sites").json()["sites"]])

    def test_big_site_asks_first_then_continues(self):
        site_run.CONFIRM_PAGES = 2
        sid = self.begin()
        s = self.wait(sid, "confirm", "error")
        self.assertEqual((s["status"], s["totals"]["left"], s["totals"]["linked"]), ("confirm", 7, 0))
        self.assertGreater(s["estimate"]["jev_cost"], s["estimate_first"]["jev_cost"])
        self.api.post(f"/api/sites/{sid}/start", json={"limit": 2})
        s = self.wait(sid, "stopped")
        self.assertEqual((s["totals"]["linked"], s["totals"]["left"]), (2, 5))
        self.assertEqual({r["type"] for r in s["rows"] if r["status"] == "done"}, {"blog"})     # blog posts go first
        site_run.RUNS.pop(sid)                      # a server restart: the run comes back from disk
        self.api.post(f"/api/sites/{sid}/start", json={})
        s = self.wait(sid, "done")
        self.assertEqual((s["totals"]["linked"], s["totals"]["left"]), (5, 0))

    def test_restart_in_the_middle_shows_as_stopped(self):
        sid = self.begin()
        self.wait(sid, "done")
        run = site_run.RUNS.pop(sid)
        run.status = "running"
        next(iter(run.rows.values()))["status"] = "working"
        run.save()
        s = self.api.get(f"/api/sites/{sid}").json()
        self.assertEqual((s["status"], s["totals"]["left"]), ("stopped", 1))

    def test_stop(self):
        real, gate = server.SITE_ENGINE.link_page, threading.Event()

        def slow(*a):
            gate.wait(5)
            return real(*a)
        server.SITE_ENGINE.link_page = slow
        sid = self.begin()
        for _ in range(200):
            if any(r["status"] == "working" for r in self.api.get(f"/api/sites/{sid}").json()["rows"]):
                break
            time.sleep(0.02)
        self.assertEqual(self.begin(), sid)          # entering it again while it runs shows the same run
        self.api.post(f"/api/sites/{sid}/stop")
        gate.set()
        s = self.wait(sid, "stopped")
        self.assertGreater(s["totals"]["left"], 0)
        self.assertFalse([r for r in s["rows"] if r["status"] == "working"])

    def test_same_failure_on_every_page_stops_the_run(self):
        def broken(*a):
            raise RuntimeError("Jev unavailable (no credit)")
        server.SITE_ENGINE.link_page = broken
        s = self.wait(self.begin(), "stopped", "done")
        self.assertEqual(s["status"], "stopped")
        self.assertIn("no credit", s["error"])
        self.assertGreater(s["totals"]["left"], 0)

    def test_no_credit_stops_the_run_at_the_first_page(self):
        calls, real = [], server.SITE_ENGINE.link_page

        def no_credit(*args):
            calls.append(1)
            raise AccountError("The OpenAI account has no credit left.")
        server.SITE_ENGINE.link_page = no_credit
        sid = self.begin()
        s = self.wait(sid, "stopped", "done")
        self.assertEqual(s["status"], "stopped")
        self.assertIn("no credit left. Then press Continue", s["error"])
        self.assertLessEqual(len(calls), server.SITE_ENGINE.parallel)
        server.SITE_ENGINE.link_page = real          # the account was topped up
        self.assertEqual(self.api.post(f"/api/sites/{sid}/start", json={}).status_code, 200)
        s = self.wait(sid, "stopped", "done")
        self.assertEqual((s["status"], s["error"]), ("done", ""))

    def test_site_that_cannot_be_read_keeps_the_last_results(self):
        sid = self.begin()
        self.wait(sid, "done")
        self.pages, self.sitemap = {}, False
        s = self.wait(self.begin(), "error")
        self.assertIn("Couldn't find any pages", s["error"])
        site_run.RUNS.pop(sid)
        self.assertEqual(self.api.get(f"/api/sites/{sid}").json()["totals"]["linked"], 5)

    def test_no_sitemap_follows_links(self):
        self.sitemap = False
        links = "".join(f'<a href="{u}">x</a>' for u in self.pages if "/blog/" in u)
        self.pages[f"{self.base}/"] = html("Home", [FILLER * 4])
        self.pages[f"{self.base}/blog/"] = f"<body>{links}<a href='https://other.example/'>o</a><a href='/a.pdf'>p</a></body>"
        found = dict(site_pages.crawl_inventory(self.base, fetcher=self.fetch))
        self.assertEqual(len([u for u in found if "/blog/" in u]), 4)
        self.assertIn(f"{self.base}/services/", found)
        self.assertNotIn(f"{self.base}/blog/", found)          # read for its links, not a page to link
        self.assertFalse([u for u in found if "other.example" in u or u.endswith(".pdf")])
        self.assertEqual(self.wait(self.begin(), "done", "error")["status"], "done")

    def test_wordpress_content_missing_from_the_sitemap(self):
        """A travel site: tours aren't in the sitemap, vendor listings are noindex."""
        b, para = self.base, f"See our Kerala backwater tour with kids. {FILLER * 5}"
        tour, listing, late = f"{b}/tours/kerala-backwater-tour/", f"{b}/listing/shop/", f"{b}/late-post/"
        desc = "<meta name='description' content='Five nights in Kerala'>"
        self.pages[f"{b}/kerala-guide/"] = html("Kerala guide", [para])
        extra = {tour: html("Kerala backwater tour", ["Day by day."]).replace("</head>", desc + "</head>"),
                 f"{b}/tours/kerala-backwater-tour-copy/": html("Copy", ["x"]),
                 f"{b}/tours/blank/": "<html><head><title>Blank</title></head><body></body></html>",
                 listing: html("Shop", [FILLER]).replace("</head>", "<meta content='nofollow, noindex' name='robots'></head>"),
                 f"{b}/login-page/": html("Login", [FILLER * 5]), late: html("Late post", [para])}
        self.wp = {"post": [late], "page": [f"{b}/login-page/"], "listing": [listing],
                   "tf_tours": [u for u in extra if "/tours/" in u]}
        real, sitemap = self.fetch, dict(self.pages)
        sitemap_source.fetch = site_pages._fetch = lambda u, timeout=20: extra[u] if u in extra else real(u)
        s = self.wait(self.begin(), "done", "error")
        rows = self.rows(s)
        self.assertEqual(s["error"], "")
        self.assertIn("/late-post/", rows)                       # a post the sitemap forgot gets suggestions
        for no in ("/tours/kerala-backwater-tour/", "/listing/shop/", "/login-page/"):
            self.assertNotIn(no, rows)
        self.assertEqual((s["map"]["targets"], s["map"]["hidden"]), (1, 1))      # the copy and the blank one are out
        p = self.api.get(f"/api/sites/{self.host}/pages/{rows['/kerala-guide/']['id']}").json()
        self.assertIn(tour, [x["url"] for x in p["suggestions"]])                # and the tour can be linked
        self.assertEqual(len(rows), len(sitemap) + 1)

    def test_leave_out(self):
        self.api.post("/api/sites", json={"url": self.host, "leave_out": "/services/, /blog/anchor"})
        s = self.wait(self.host, "done")
        self.assertNotIn("/services/", self.rows(s))
        self.assertEqual((len(s["rows"]), s["leave_out"]), (5, ["/services/", "/blog/anchor"]))

    def test_pages_do_not_look_edited_to_each_other(self):
        """The inventory must not change from page to page: a change makes Jev re-check cached answers."""
        from inventory import Inventory
        self.wait(self.begin(), "done")
        self.assertEqual(Inventory.for_site(self.base).version, 1)

    def test_bad_address(self):
        for bad in ("", "nonsense"):
            self.assertEqual(self.api.post("/api/sites", json={"url": bad}).status_code, 400)
        self.assertEqual(self.api.get("/api/sites/never-read.example").status_code, 404)


class PartsTest(unittest.TestCase):
    def test_answers_go_to_the_page_file(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "1.json.gz")
        token = jev_client.CACHE_FILE.set(path)
        try:
            c = jev_client.JevClient(mock=False)
        finally:
            jev_client.CACHE_FILE.reset(token)
        c._real = lambda state, spec: ({"a": 1}, 10)
        c.ask("terms", {"x": 1}, {})
        c.flush()
        self.assertEqual(len(jev_client._load_json(path, {})), 1)
        self.assertFalse(os.path.exists(jev_client.ANSWER_CACHE_PATH))
        self.assertEqual(jev_client.JevClient(mock=False)._cache_path, jev_client.ANSWER_CACHE_PATH)

    def test_single_refresh_goes_before_the_next_page(self):
        server._QUEUE.append("someone")
        got = threading.Event()

        def page():
            with server._background_slot():
                got.set()
        t = threading.Thread(target=page, daemon=True)
        t.start()
        self.assertFalse(got.wait(0.5))
        server._QUEUE.clear()
        self.assertTrue(got.wait(3))

    def test_utility_pages(self):
        from page_types import classify
        b, page, post = "https://x.example/", "https://x.example/page-sitemap.xml", "https://x.example/post-sitemap.xml"
        for u in ("login-page", "organizer-dashboard", "refund-and-cancellation-policy", "terms-and-conditions", "ical",
                  "event-agreement", "post-an-event", "choose-membership-plan", "my-profile"):
            self.assertEqual(classify(f"{b}{u}/", sitemap=page), "junk", u)
        for u in ("seo-dashboard", "events", "rank-tracking-dashboard", "family-tours"):
            self.assertEqual(classify(f"{b}{u}/", sitemap=page), "page", u)
        self.assertEqual(classify(f"{b}best-refund-policy/", sitemap=post), "blog")        # an article about one

    def test_noindex(self):
        self.assertTrue(sitemap_source.is_noindex("<meta name='robots' content='nofollow, noindex'>"))
        self.assertTrue(sitemap_source.is_noindex('<meta content="noindex" name="robots">'))
        self.assertFalse(sitemap_source.is_noindex('<meta name="robots" content="index, follow"><p>noindex</p>'))
        self.assertFalse(sitemap_source.is_noindex('<meta name="description" content="what noindex means">'))

    def test_csv_cells_are_never_formulas(self):
        self.assertEqual(site_run._cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(site_run._cell("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
