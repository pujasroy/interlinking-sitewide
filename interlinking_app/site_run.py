"""
site_run.py - internal-link suggestions for a WHOLE website: enter its URL, get every page's suggestions.
==========================================================================================================

WHERE IT SITS
  Next to server.py's single-post refresh, and built on it: every page goes through exactly the same
  steps (server.link_site_page -> pipeline.refresh_internal_links). This file only decides which pages,
  in what order, and keeps the results.

WHAT IT DOES
  1  reads the site's pages from its sitemap, plus whatever its WordPress publishes that the sitemap leaves out
     (or by following its links), and loads / builds its topical map. Types the site added to WordPress (tours,
     products) are pages to link TO; pages hidden from search engines (noindex) are left out altogether
  2  up to SITE_CONFIRM_PAGES pages: starts on its own. More: shows the estimated cost and time first
  3  blog posts first, then the static pages: downloads each page, links it, saves its suggestions
  Suggestions only - nothing is ever written to the website.

  "Links into this page" (part 3 of a single refresh) isn't run here: every page of the site gets its own
  outgoing suggestions, so the links into a page are already among the other pages' suggestions
  (each row counts them as `incoming`).

STATUS   reading -> confirm -> running -> done | stopped | error
  A run is kept per site in site_runs/<site>/ and saved after every page. After a server restart it shows
  as stopped and "Continue" carries on with the pages that are left. Running a site again re-checks every
  page, but unchanged questions come from the cache (cheap and fast).
    run.json            the run and one row per page
    pages/<id>.json.gz  one page: its suggestions and the refreshed HTML
    jev/<id>.json.gz    Jev's answers for that page (jev_client.CACHE_FILE)

SETTINGS
  SITE_CONFIRM_PAGES  100    sites with more pages ask before starting
  SITE_MIN_WORDS      60     pages with less text than this are skipped

MAIN NAMES
  SiteRun              one website's run      make_router(check, engine)   the /api/sites routes
  engine (from server.py): read_site(run), link_page(job, site, entry), slot(), new_job(entry), log_to(job), parallel
"""
from __future__ import annotations

import csv
import io
import os
import re
import threading
import time
import traceback
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

import _paths  # noqa: F401  (finds the shared core/ folder)
import data_dir
import jev_client
from llm_proposer import AccountError
from site_pages import norm, site_root
from sitemap_source import stable_id

RUNS_DIR = data_dir.path("site_runs")
CONFIRM_PAGES = int(os.environ.get("SITE_CONFIRM_PAGES", "100"))
TRY_PAGES = 5                      # "Try 5 pages first": judge the suggestions before paying for a big site
MIN_WORDS = int(os.environ.get("SITE_MIN_WORDS", "60"))
# before a run has its own numbers: averages of the fresh (uncached) single refreshes of October 2026
EST_JEV_COST, EST_SECONDS = 0.022, 150
MAX_ENGINE_FAILURES = 3            # this many pages in a row failing the same way = a real problem, stop
ORDER = {"blog": 0, "resource": 1, "docs": 1, "glossary": 1, "template": 1}      # blog posts first, static pages after


class PageUnreadable(Exception):
    """This page can't be linked (dead, or nothing to read) - says nothing about the rest of the site."""


class PageTooShort(PageUnreadable):
    pass


def site_id(url: str) -> str:
    """'https://www.Example.com/blog' -> 'example.com' (one run is kept per site)"""
    return re.sub(r"^www\.", "", urlparse(site_root(url)).netloc)


def _dir(sid: str) -> str:
    return os.path.join(RUNS_DIR, re.sub(r"[^a-z0-9.-]+", "_", sid.lower()).strip(".") or "site")


class SiteRun:
    ACTIVE = ("reading", "running")

    def __init__(self, url: str, sitemap_url: str, engine, leave_out: Optional[List[str]] = None):
        self.id = site_id(url)
        self.url, self.sitemap_url, self.engine = site_root(url), sitemap_url, engine
        self.leave_out = leave_out or []             # parts of addresses: "/product/" leaves the whole shop out
        self.status, self._stage, self.error = "reading", "Starting...", ""
        self.created = time.time()
        self.rows: Dict[str, Dict] = {}              # page id -> what the table shows
        self.map: Dict = {}
        self.total_cost, self.total_seconds, self.timed = 0.0, 0.0, 0      # of the pages linked so far
        self.lines: List[str] = []
        self.rev = 0                                 # goes up with every change, so the page asks only for news
        self.site = None                             # the site's pages in memory - only while working
        self.stopping = False
        self._failures = 0
        self._batch: set = set()                     # the pages this start works through (all, or the first N)
        self._lock = threading.RLock()

    # ------------------------------------------------ progress (the same calls a single refresh's Job takes)
    @property
    def stage(self):
        return self._stage

    @stage.setter
    def stage(self, text):
        self._stage = text

    def log(self, line: str):
        self.lines = (self.lines + [line[:300]])[-60:]

    def set(self, _step: str, stage: str):
        self.stage = stage
        self.log(stage)

    # ------------------------------------------------ storage
    KEEP = ("id", "url", "sitemap_url", "status", "error", "created", "rows", "map", "total_cost", "total_seconds",
            "timed", "rev", "leave_out")

    def save(self):
        with self._lock:
            if not self.rows and (jev_client._load_json(os.path.join(_dir(self.id), "run.json"), None) or {}).get("rows"):
                return                               # the site couldn't be read this time: keep the last results
            os.makedirs(_dir(self.id), exist_ok=True)
            jev_client._save_json(os.path.join(_dir(self.id), "run.json"),
                                  {**{k: getattr(self, k) for k in self.KEEP}, "stage": self._stage})

    @classmethod
    def load(cls, sid: str, engine) -> Optional["SiteRun"]:
        data = jev_client._load_json(os.path.join(_dir(sid), "run.json"), None)
        if not data or data.get("id") != sid:
            return None
        run = cls(data["url"], data["sitemap_url"], engine)
        for k in cls.KEEP:
            if k in data:                            # a run saved before a setting existed
                setattr(run, k, data[k])
        run._stage = data.get("stage", "")
        if run.status in cls.ACTIVE:                 # the server restarted in the middle of it
            if run.rows:
                run.status, run._stage = "stopped", "The server restarted. Continue carries on with the pages left."
            else:
                run.status, run.error = "error", "The server restarted while the site was being read. Start it again."
        for r in run.rows.values():
            if r["status"] == "working":
                r["status"] = "waiting"
        return run

    def page_file(self, pid: str, kind: str = "pages") -> str:
        return os.path.join(_dir(self.id), kind, f"{int(pid)}.json.gz")

    def page(self, pid: str) -> Optional[Dict]:
        return jev_client._load_json(self.page_file(pid), None)

    # ------------------------------------------------ what the screen gets
    def _touch(self, row: Dict, **changes):
        with self._lock:
            self.rev += 1
            row.update(changes, rev=self.rev)

    def _left(self) -> int:
        return sum(1 for r in self.rows.values() if r["status"] in ("waiting", "working"))

    def estimate(self, pages: int) -> Dict:
        """Jev's cost and the time for `pages` more pages: from this run once 3 pages are done."""
        known = self.timed >= 3
        cost = self.total_cost / self.timed if known else EST_JEV_COST
        secs = self.total_seconds / self.timed if known else EST_SECONDS
        return {"pages": pages, "jev_cost": round(cost * pages, 2), "measured": known,
                "minutes": round(secs * pages / max(1, min(self.engine.parallel, pages or 1)) / 60)}

    def view(self, since: int = -1) -> Dict:
        with self._lock:
            rows = list(self.rows.values())
            count = lambda *st: sum(1 for r in rows if r["status"] in st)
            left = self._left()
            now = [r for r in rows if r["id"] in self._batch and r["status"] in ("waiting", "working")]
            return {"id": self.id, "url": self.url, "status": self.status, "stage": self._stage, "error": self.error,
                    "stopping": self.stopping, "log": self.lines[-8:], "map": self.map, "rev": self.rev,
                    "created": self.created, "confirm_pages": CONFIRM_PAGES,
                    "totals": {"pages": len(rows), "linked": count("done"), "skipped": count("skipped"),
                               "failed": count("failed"), "left": left,
                               "suggestions": sum(r["links"] for r in rows), "review": sum(r["review"] for r in rows),
                               "jev_cost": round(self.total_cost, 4)},
                    "estimate": self.estimate(len(now) if self.status == "running" and self._batch else left), "estimate_first": self.estimate(min(left, CONFIRM_PAGES)), "leave_out": self.leave_out,
                    "estimate_try": self.estimate(min(left, TRY_PAGES)),
                    "rows": [r for r in rows if r["rev"] > since]}

    # ------------------------------------------------ the work
    def start(self):
        threading.Thread(target=self._guard, args=(self._read_then_link,), daemon=True).start()

    def resume(self, limit: int = 0):
        """Link the pages that are left (and retry failed ones); limit: at most this many of them."""
        with self._lock:
            if self.status in self.ACTIVE:
                return
            self.status, self.error, self.stopping, self._failures = "running", "", False, 0
            self._batch = set()
            self.stage = "Starting..."
            for r in self.rows.values():
                if r["status"] == "failed":
                    self._touch(r, status="waiting", note="")
        threading.Thread(target=self._guard, args=(self._link_all, limit), daemon=True).start()

    def stop(self):
        if self.status == "running":
            self.stopping = True
            self.stage = "Stopping after the pages being linked now..."

    def _guard(self, fn: Callable, *args):
        with self.engine.log_to(self):
            try:
                fn(*args)
            except (ValueError, AccountError) as exc:    # a message meant for the user (no sitemap, no credit, ...)
                self.status, self.error = "error", str(exc)
            except Exception as exc:
                traceback.print_exc()
                self.status, self.error = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
            finally:
                self.site, self.stopping = None, False
                try:
                    self.save()
                except Exception:
                    traceback.print_exc()

    def _read(self):
        with self.engine.slot():
            self.site = self.engine.read_site(self)
        self.map = {"broad": len(self.site.map["broad"]), "topics": len(self.site.map["topics"]),
                    "targets": sum(1 for p in self.site.pages if p["url"] in self.site.targets),
                    "hidden": self.site.hidden}

    def _read_then_link(self):
        self.save()
        self._read()
        pages = [p for p in self.site.pages if p["url"] not in self.site.targets]
        pages.sort(key=lambda p: ORDER.get(p["page_type"], 2))      # blog posts first, else the sitemap's order
        with self._lock:
            for p in pages:
                pid = str(stable_id(p["url"]))
                if pid not in self.rows:
                    self.rows[pid] = {"id": pid, "url": p["url"], "title": p["title"], "type": p["page_type"],
                                      "status": "waiting", "links": 0, "review": 0, "incoming": 0, "note": "", "rev": 0}
                    self._touch(self.rows[pid])
        if len(self.rows) > CONFIRM_PAGES:
            self.status = "confirm"
            self.set("", f"Found {len(self.rows):,} pages.")
            return
        self.status = "running"
        self._link_all()

    def _link_all(self, limit: int = 0):
        if self.site is None:                        # continuing later, or after a restart
            self._read()
        self.save()
        entries = {str(stable_id(p["url"])): p for p in self.site.pages}
        todo = [r for r in self.rows.values() if r["status"] == "waiting"]
        todo = todo[:limit] if limit else todo
        self._batch = {r["id"] for r in todo}
        todo.reverse()                               # workers take from the end

        def worker():
            with self.engine.log_to(self):
                while not self.stopping:
                    with self._lock:
                        row = todo.pop() if todo else None
                    if row is None:
                        return
                    with self.engine.slot():
                        if self.stopping:
                            return
                        self._one(row, entries.get(row["id"]))
                    self.save()

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, self.engine.parallel))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for r in self.rows.values():                 # a worker that died left its page half-way
            if r["status"] == "working":
                self._touch(r, status="waiting")
        left, t = self._left(), self.view()["totals"]
        if self.error:
            self.status = "stopped"
            self.set("", "Stopped.")
        elif left:
            self.status = "stopped"
            self.set("", f"Stopped with {left:,} pages left.")
        else:
            self.status = "done"
            self.set("", f"Done: {t['suggestions']:,} links suggested on {t['linked']:,} pages.")

    def _one(self, row: Dict, entry: Optional[Dict]):
        """One page: download it, link it, save its suggestions."""
        if entry is None:
            return self._touch(row, status="skipped", note="Not on the site any more")
        self._touch(row, status="working", note="")
        left = self._left()
        self.stage = f"Linking pages: {len(self.rows) - left:,} of {len(self.rows):,} checked"
        job, t0 = self.engine.new_job(entry), time.time()
        token = jev_client.CACHE_FILE.set(self._jev_file(row["id"]))
        try:
            with self.engine.log_to(job):
                result = self.engine.link_page(job, self.site, entry, MIN_WORDS)
        except PageUnreadable as exc:
            return self._touch(row, status="skipped" if isinstance(exc, PageTooShort) else "failed", note=str(exc)[:200])
        except Exception as exc:
            traceback.print_exc()
            note = str(exc)[:300] if isinstance(exc, (ValueError, RuntimeError)) else f"{type(exc).__name__}: {str(exc)[:250]}"
            self._touch(row, status="failed", note=note)
            with self._lock:
                self._failures += 1
                if isinstance(exc, AccountError) and not self.error:
                    self.stopping = True
                    self.error = f"{note} Then press Continue."
                elif self._failures >= MAX_ENGINE_FAILURES and not self.error:    # no key, no credit, Jev down, ...
                    self.stopping = True
                    self.error = f"{self._failures} pages in a row failed, so the run stopped. The last one said: {note}"
            return
        finally:
            jev_client.CACHE_FILE.reset(token)
        path = self.page_file(row["id"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        jev_client._save_json(path, result)
        sug = result["suggestions"]
        with self._lock:
            self._failures = 0
            self.total_cost += result["jev_cost"]
            self.total_seconds += time.time() - t0
            self.timed += 1
            self._touch(row, status="done", links=len(sug), review=sum(1 for s in sug if s["needs_review"]),
                        note="OpenAI gave no answer for some paragraphs, so a few links may be missing"
                             if result["incomplete"] else "")
            for s in sug:                            # links INTO the other pages
                target = self.rows.get(str(stable_id(s["url"] or "")))
                if target is not None:
                    self._touch(target, incoming=target["incoming"] + 1)

    def _jev_file(self, pid: str) -> str:
        path = self.page_file(pid, "jev")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    # ------------------------------------------------ export
    def csv(self) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Page", "Page URL", "Link these words", "To page", "To URL", "Paragraph now", "Paragraph with the link",
                    "Kind", "How it was chosen", "Needs review"])
        kinds = {"cluster": "Topic cluster", "paragraph": "Paragraph match", "repointed": "Existing link, better page"}
        for r in list(self.rows.values()):
            if r["status"] != "done" or not r["links"]:
                continue
            for s in (self.page(r["id"]) or {}).get("suggestions", []):
                c = s["context"]
                w.writerow([_cell(x) for x in (
                    r["title"], r["url"], s["anchor"], s["page_title"], s["url"], s["paragraph"],
                    c["before"] + s["anchor"] + c["after"], kinds.get(s["route"], s["route"]), s["how"],
                    "yes" if s["needs_review"] else "")])
        return "\ufeff" + out.getvalue()             # the mark Excel needs to read it as UTF-8


def _cell(x) -> str:
    """Page text that starts like a formula must stay text in Excel / Sheets."""
    x = str(x or "")
    return "'" + x if x[:1] in ("=", "+", "-", "@", "\t", "\r") else x


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
class SiteIn(BaseModel):
    url: str
    sitemap_url: str = ""
    leave_out: str = ""                # "/product/, /tag/": pages whose address contains one of these


class StartIn(BaseModel):
    limit: int = 0                     # 0 = every page left


RUNS: Dict[str, SiteRun] = {}
_RUNS_LOCK = threading.Lock()


def get_run(sid: str, engine) -> Optional[SiteRun]:
    with _RUNS_LOCK:
        if sid not in RUNS:
            run = SiteRun.load(sid, engine)
            if run is None:
                return None
            RUNS[sid] = run
        return RUNS[sid]


def make_router(check: Callable, engine):
    router = APIRouter()

    def found(sid: str, pw: Optional[str]) -> SiteRun:
        check(pw)
        run = get_run(sid, engine)
        if run is None:
            raise HTTPException(404, "There's no run for this website. Enter its address to start one.")
        return run

    @router.get("/api/sites")
    def sites(x_app_password: Optional[str] = Header(None)):
        check(x_app_password)
        ids = set(RUNS)
        for d in os.listdir(RUNS_DIR) if os.path.isdir(RUNS_DIR) else []:
            data = jev_client._load_json(os.path.join(RUNS_DIR, d, "run.json"), None)
            if data:
                ids.add(data["id"])
        runs = sorted(filter(None, (get_run(i, engine) for i in ids)), key=lambda r: -r.created)
        return {"sites": [{k: v for k, v in r.view(r.rev).items() if k in ("id", "status", "created", "totals")}
                          for r in runs[:12]]}

    @router.post("/api/sites")
    def new_site(body: SiteIn, x_app_password: Optional[str] = Header(None)):
        check(x_app_password)
        try:
            if not body.url.strip():
                raise ValueError("Enter the website's address, like example.com.")
            run = SiteRun(body.url, body.sitemap_url.strip(), engine,
                          [x.strip().lower() for x in re.split(r"[,\s]+", body.leave_out) if len(x.strip("/ ")) > 1])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        old = get_run(run.id, engine)
        with _RUNS_LOCK:
            old = RUNS.get(run.id) or old
            if old is not None and old.status in SiteRun.ACTIVE:       # already going: show that one
                return {"id": old.id}
            RUNS[run.id] = run
        run.start()
        return {"id": run.id}

    @router.get("/api/sites/{sid}")
    def site(sid: str, since: int = -1, x_app_password: Optional[str] = Header(None)):
        return found(sid, x_app_password).view(since)

    @router.post("/api/sites/{sid}/start")
    def start(sid: str, body: StartIn, x_app_password: Optional[str] = Header(None)):
        run = found(sid, x_app_password)
        if not run.rows:
            raise HTTPException(400, "The site hasn't been read yet. Start it again.")
        run.resume(max(0, body.limit))
        return {"id": run.id}

    @router.post("/api/sites/{sid}/stop")
    def stop(sid: str, x_app_password: Optional[str] = Header(None)):
        run = found(sid, x_app_password)
        run.stop()
        return {"id": run.id}

    @router.get("/api/sites/{sid}/pages/{pid}")
    def page(sid: str, pid: int, x_app_password: Optional[str] = Header(None)):
        data = found(sid, x_app_password).page(str(pid))
        if data is None:
            raise HTTPException(404, "This page has no suggestions yet.")
        return data

    @router.get("/api/sites/{sid}/suggestions.csv")
    def suggestions_csv(sid: str, x_app_password: Optional[str] = Header(None)):
        run = found(sid, x_app_password)
        name = re.sub(r"[^a-z0-9.-]+", "-", run.id)
        return Response(run.csv(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}-internal-links.csv"'})

    return router
