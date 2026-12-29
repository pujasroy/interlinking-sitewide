// Internal links for a whole website - front end of site_run.py (/api/sites).
// The page's address keeps the site (#example.com), so a run can be reopened or shared.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const { el, frameDoc } = ILR;
  const state = { needsPassword: false, id: null, created: 0, rev: -1, timer: null, rows: new Map(), items: new Map(),
                  selected: null, shown: "", last: null };

  const api = ILR.api(() => {
    const h = { "Content-Type": "application/json" };
    if (state.needsPassword) h["X-App-Password"] = $("password").value;
    return h;
  });
  const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body || {}) });
  const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many || one + "s"}`;
  const wakeNote = (on) => { $("wake-note").hidden = !on; };

  // ---------------------------------------------------------------- start
  api("/api/config", {}, { onWait: wakeNote }).then((cfg) => {
    state.needsPassword = cfg.needs_password;
    $("pw-field").hidden = !cfg.needs_password;
    $("mock-note").hidden = !cfg.mock;
    try { const pw = sessionStorage.getItem("ilr-pw"); if (pw) $("password").value = pw; } catch (_) {}
    if (cfg.needs_password && !$("password").value) return;
    if (location.hash.length > 1) open(decodeURIComponent(location.hash.slice(1)));
    else recent();
  }).catch((e) => formError(e.message));

  function formError(msg) { $("form-error").textContent = msg; $("form-error").hidden = !msg; }

  async function recent() {
    let sites = [];
    try { sites = (await api("/api/sites")).sites; } catch (_) { return; }
    const ul = $("recent-list");
    ul.innerHTML = "";
    $("recent").hidden = !sites.length;
    const words = { done: "", reading: "reading now", running: "working now", stopped: "stopped", confirm: "ready to start",
                    error: "stopped with an error" };
    for (const s of sites) {
      const li = el("li"), b = el("button", "recent-site");
      b.type = "button";
      b.append(el("b", "", s.id),
               el("span", "", [plural(s.totals.suggestions, "suggestion") + " on " + plural(s.totals.pages, "page"),
                               words[s.status], new Date(s.created * 1000).toLocaleDateString()].filter(Boolean).join(" · ")));
      b.addEventListener("click", () => open(s.id));
      li.append(b);
      ul.append(li);
    }
  }

  $("form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    formError("");
    const url = $("url").value.trim();
    if (!url) { formError("Enter the website's address, like example.com."); return $("url").focus(); }
    $("go").disabled = true;
    try {
      try { if (state.needsPassword) sessionStorage.setItem("ilr-pw", $("password").value); } catch (_) {}
      const r = await post("/api/sites", { url, sitemap_url: $("sitemap_url").value, leave_out: $("leave_out").value });
      open(r.id);
    } catch (e) { formError(e.message); } finally { $("go").disabled = false; }
  });

  function open(id) {
    clearTimeout(state.timer);
    Object.assign(state, { id, created: 0, rev: -1, selected: null, shown: "", last: null });
    clearRows();
    history.replaceState(null, "", "#" + encodeURIComponent(id));
    $("screen-input").hidden = true;
    $("screen-site").hidden = false;
    $("site-name").textContent = id;
    $("site-sub").textContent = "";
    for (const x of ["error-box", "choice", "summary", "grid", "csv", "stop", "again", "bar", "log"]) $(x).hidden = true;
    $("stage").textContent = "Opening…";
    $("eta").textContent = "";
    window.scrollTo(0, 0);
    poll();
  }

  $("back").addEventListener("click", () => {
    clearTimeout(state.timer);
    state.id = null;
    history.replaceState(null, "", location.pathname);
    $("screen-site").hidden = true;
    $("screen-input").hidden = false;
    recent();
  });
  $("stop").addEventListener("click", () => act("stop"));
  $("again").addEventListener("click", async () => {
    $("again").disabled = true;
    try { await post("/api/sites", { url: state.last.url, leave_out: state.last.leave_out.join(", ") }); open(state.id); }
    catch (e) { showError(e.message); } finally { $("again").disabled = false; }
  });

  async function act(what, body) {
    clearTimeout(state.timer);
    try { await post(`/api/sites/${encodeURIComponent(state.id)}/${what}`, body); } catch (e) { showError(e.message); }
    poll();
  }

  $("csv").addEventListener("click", async () => {
    const b = $("csv");
    b.disabled = true;
    try {
      const h = state.needsPassword ? { "X-App-Password": $("password").value } : {};
      const res = await fetch(`/api/sites/${encodeURIComponent(state.id)}/suggestions.csv`, { headers: h });
      if (!res.ok) throw new Error();
      const a = el("a");
      a.href = URL.createObjectURL(await res.blob());
      a.download = `${state.id.replace(/[^a-z0-9.-]+/g, "-")}-internal-links.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (_) { showError("The CSV couldn't be downloaded. Try again."); } finally { b.disabled = false; }
  });

  // ---------------------------------------------------------------- progress
  async function poll() {
    const id = state.id;
    if (!id) return;
    let s;
    try {
      s = await api(`/api/sites/${encodeURIComponent(id)}?since=${state.rev}`, {}, {
        retryFor: 180000, onWait: (on) => { if (on) $("stage").textContent = "Reconnecting to the server…"; } });
    } catch (e) {
      if (id !== state.id) return;
      $("stage").textContent = "";
      return showError(e.message);
    }
    if (id !== state.id) return;
    if (state.created && s.created !== state.created) {     // the site was started again meanwhile
      state.created = 0; state.rev = -1; state.selected = null; clearRows();
      return poll();
    }
    state.created = s.created;
    state.rev = s.rev;
    render(s);
    if (s.status === "reading" || s.status === "running") state.timer = setTimeout(poll, 2000);
  }

  const time = (min) => (min < 1 ? "under a minute" : min < 90 ? `about ${plural(min, "minute")}` : `about ${plural(Math.round(min / 60), "hour")}`);
  const cost = (e) => `about $${e.jev_cost.toFixed(2)} for Jev, plus MiniMax`;

  function render(s) {
    state.last = s;
    const t = s.totals, active = s.status === "reading" || s.status === "running";
    $("site-sub").textContent = t.pages ? [plural(t.pages, "page"), s.map.targets && `${plural(s.map.targets, "more page")} to link to`,
      s.map.hidden && `${plural(s.map.hidden, "page")} hidden from Google left out`,
      s.map.topics && `${plural(s.map.topics, "subtopic")} in its topical map`].filter(Boolean).join(" · ") : "";
    $("stage").textContent = s.stage;
    $("log").hidden = s.status !== "reading";
    $("log").textContent = (s.log || []).join("\n");
    $("stop").hidden = s.status !== "running";
    $("stop").disabled = s.stopping;
    $("again").hidden = active || s.status === "confirm";
    $("csv").hidden = !t.suggestions;

    const working = s.status === "running" && t.pages > 0 && s.stage.startsWith("Linking");
    $("bar").hidden = !working;
    $("bar").setAttribute("aria-valuemax", t.pages);
    $("bar").setAttribute("aria-valuenow", t.pages - t.left);
    $("bar-fill").style.width = `${t.pages ? (100 * (t.pages - t.left)) / t.pages : 0}%`;
    $("eta").textContent = working && t.left && !s.stopping
      ? `${time(s.estimate.minutes)} left${s.estimate.measured ? "" : ", a first guess"}. You can close this page: the work continues, and this address reopens it.` : "";

    if (s.error) showError(s.error); else $("error-box").hidden = true;
    renderChoice(s);

    $("summary").hidden = !t.pages || s.status === "confirm";
    $("summary").innerHTML = "";
    const stat = (n, label, cls) => { const d = el("div", "stat " + (cls || "")); d.append(el("b", "", n), el("span", "", label)); $("summary").append(d); };
    stat(t.suggestions.toLocaleString(), "links suggested", "pm");
    stat(t.linked.toLocaleString(), "pages linked");
    if (t.review) stat(t.review.toLocaleString(), "to review", "review");
    if (t.skipped) stat(t.skipped.toLocaleString(), "skipped");
    if (t.failed) stat(t.failed.toLocaleString(), "failed", "review");
    if (t.left) stat(t.left.toLocaleString(), "left");
    stat(`$${t.jev_cost.toFixed(2)}`, "Jev cost");

    if (s.rows.length) {
      $("grid").hidden = false;
      for (const r of s.rows) renderRow(r);
      applyFilter();
    }
  }

  // a big site asks first; a stopped one can carry on
  function renderChoice(s) {
    const box = $("choice"), left = s.totals.left + (s.status === "confirm" ? 0 : s.totals.failed);
    const show = s.status === "confirm" || ((s.status === "stopped" || s.status === "error" || s.status === "done") && left > 0);
    box.hidden = !show;
    if (!show) return;
    const key = [s.status, left].join();
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.innerHTML = "";
    const btn = (label, cls, limit) => {
      const b = el("button", cls, label);
      b.type = "button";
      b.addEventListener("click", () => { box.dataset.key = ""; act("start", { limit }); });
      return b;
    };
    if (s.status === "confirm") {
      const few = s.estimate_try, some = s.estimate_first, all = s.estimate;
      box.append(el("p", "", `Checking all of them takes ${time(all.minutes)} and costs ${cost(all)}. ` +
        `Try ${few.pages} first (${time(few.minutes)}, ${cost(few)}) to judge the suggestions, then continue from there.`));
      const row = el("div", "actions");
      row.append(btn(`Try ${few.pages} pages first`, "primary", few.pages), btn(`First ${some.pages}`, "ghost", some.pages), btn(`Check all ${all.pages.toLocaleString()}`, "ghost", 0));
      box.append(row);
    } else {
      const row = el("div", "actions");
      if (s.totals.left) {
        row.append(btn(`Continue with the ${plural(left, "page")} left`, "primary", 0));
        if (left > s.confirm_pages) row.prepend(btn(`Next ${s.estimate_try.pages}`, "ghost", s.estimate_try.pages));
        if (left > s.confirm_pages) row.append(btn(`Only the next ${s.confirm_pages}`, "ghost", s.confirm_pages));
        row.append(el("span", "hint", `${time(s.estimate.minutes)}, ${cost(s.estimate)}`));
      } else row.append(btn(`Try the ${plural(left, "failed page")} again`, "ghost", 0));
      box.append(row);
    }
  }

  function showError(msg) {
    const box = $("error-box");
    box.textContent = msg;
    box.hidden = false;
  }

  // ---------------------------------------------------------------- the list of pages
  function clearRows() {
    state.rows.clear(); state.items.clear();
    $("list").innerHTML = "";
    $("choice").dataset.key = "";
    $("detail").innerHTML = "";
    $("detail").append(el("p", "hint", "Pick a page to see its suggested links."));
  }

  function rowState(r) {
    if (r.status === "done") return r.links ? [plural(r.links, "link"), "c-linked"] : ["no links", "c-skipped"];
    return { waiting: ["waiting", "c-skipped"], working: ["linking…", "c-working"], skipped: ["skipped", "c-skipped"],
             failed: ["failed", "c-missed"] }[r.status];
  }

  function renderRow(r) {
    state.rows.set(r.id, r);
    let li = state.items.get(r.id);
    if (!li) {
      li = el("li");
      li.addEventListener("click", () => select(r.id));
      li.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(r.id); } });
      state.items.set(r.id, li);
      $("list").append(li);
    }
    const [label, cls] = rowState(r);
    li.className = cls + (r.status === "done" ? " clickable" : "") + (state.selected === r.id ? " selected" : "");
    li.tabIndex = r.status === "done" ? 0 : -1;
    li.innerHTML = "";
    const top = el("div", "c-top");
    top.append(el("span", "c-title", r.title), el("span", "c-state", label));
    let path = r.url;
    try { path = decodeURI(new URL(r.url).pathname); } catch (_) {}
    li.append(top, el("div", "c-detail", [path, r.incoming && `${plural(r.incoming, "suggested link")} to it`,
                                          r.review && `${r.review} to review`].filter(Boolean).join(" · ")));
    if (r.note) li.append(el("div", "c-detail c-note", r.note));
    if (state.selected === r.id && r.status === "done" && state.shown !== r.id) show(r);
  }

  function applyFilter() {
    const q = $("search").value.trim().toLowerCase(), f = $("filter").value;
    let n = 0;
    for (const [id, li] of state.items) {
      const r = state.rows.get(id);
      const ok = (!q || (r.title + " " + r.url).toLowerCase().includes(q)) &&
        (f === "all" || (f === "links" && r.links > 0) || (f === "blog" && r.type === "blog") ||
         (f === "static" && r.type !== "blog") || (f === "problem" && (r.status === "failed" || r.status === "skipped")));
      li.hidden = !ok;
      if (ok) n++;
    }
    $("none").hidden = n > 0;
  }
  $("search").addEventListener("input", applyFilter);
  $("filter").addEventListener("change", applyFilter);

  // ---------------------------------------------------------------- one page's suggestions
  function select(id) {
    const r = state.rows.get(id);
    if (!r || r.status !== "done") return;
    const old = state.items.get(state.selected);
    if (old) old.classList.remove("selected");
    state.selected = id;
    state.items.get(id).classList.add("selected");
    show(r);
    if (matchMedia("(max-width: 960px)").matches) $("detail").scrollIntoView();
  }

  async function show(r) {
    state.shown = r.id;
    const box = $("detail");
    box.innerHTML = "";
    box.append(el("p", "hint", "Loading…"));
    let p;
    try { p = await api(`/api/sites/${encodeURIComponent(state.id)}/pages/${r.id}`); }
    catch (e) { if (state.shown === r.id) { state.shown = ""; box.textContent = e.message; } return; }
    if (state.shown !== r.id) return;
    box.innerHTML = "";
    box.append(el("h3", "", p.title), link(p.url, p.url, "d-url"));
    box.append(el("p", "d-how", (p.suggestions.length ? `${plural(p.suggestions.length, "suggested link")}. ` : "No new links to suggest. ") +
      (p.existing_links ? `The page's ${plural(p.existing_links, "existing internal link")} stay${p.existing_links === 1 ? "s" : ""}.`
                        : "The page has no internal links in its text yet.")));
    for (const n of p.notes || []) box.append(el("p", "run-note", n));

    const frame = el("iframe");
    const ol = el("ol", "sug-list");
    for (const s of p.suggestions) ol.append(suggestion(s, frame));
    box.append(ol);

    const bar = el("div", "d-actions");
    const copy = el("button", "ghost", "Copy the page's HTML with these links");
    copy.type = "button";
    copy.addEventListener("click", async () => {
      const label = copy.textContent;
      try { await navigator.clipboard.writeText(p.after_html_clean); copy.textContent = "Copied"; }
      catch (_) { copy.textContent = "Copy failed. Select it in the preview"; }
      setTimeout(() => (copy.textContent = label), 1800);
    });
    if (p.suggestions.length) bar.append(copy);
    box.append(el("h4", "", "The page with the links in place"), bar);
    frame.title = `${p.title} with the suggested links`;
    frame.setAttribute("sandbox", "allow-same-origin allow-popups allow-popups-to-escape-sandbox");
    frame.srcdoc = frameDoc(p.after_html, p.url);
    box.append(frame);
  }

  function link(href, text, cls) {
    const a = el("a", cls || "", text);
    if (/^https?:/i.test(href)) a.href = href;
    a.target = "_blank"; a.rel = "noopener";
    return a;
  }

  const KIND = { cluster: ["is-cluster", "Topic cluster"], repointed: ["is-repoint", "Existing link, better page"],
                 paragraph: ["is-para", "Paragraph match"] };
  function suggestion(s, frame) {
    const [cls, kind] = KIND[s.route] || KIND.paragraph;
    const li = el("li"), c = s.context;
    const quote = el("p", "sug-text");
    quote.append(c.before, el("span", "edit-anchor " + cls, s.anchor), c.after);
    const to = el("p", "edit-to");
    to.append("Link to ", link(s.url, s.page_title || s.url));
    const meta = el("p", "edit-how", s.route === "paragraph" ? s.how[0].toUpperCase() + s.how.slice(1) : `${kind}: ${s.how}`);
    if (s.needs_review) meta.append(el("span", "tag tag-review", "review"));
    li.append(quote, to, meta);
    if (s.operation === "GENERATED_INJECTION" && s.paragraph) {
      const d = el("details", "sug-was");
      d.append(el("summary", "", "This rewords the paragraph. See it as published"), el("p", "sug-text", s.paragraph));
      li.append(d);
    }
    const find = el("button", "link-btn sug-find", "Show it in the page");
    find.type = "button";
    find.addEventListener("click", () => {
      const doc = frame.contentDocument;
      const a = doc && [...doc.querySelectorAll("a[href]")].find((x) => x.getAttribute("href") === s.url && x.textContent.trim() === s.anchor.trim());
      frame.scrollIntoView({ block: "center" });
      if (a) a.scrollIntoView({ block: "center" });
    });
    li.append(find);
    return li;
  }
})();
