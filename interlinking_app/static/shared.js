// What both screens use (index.html: one post, site.html: a whole website): drawing a post inside
// a frame, and talking to this app's server.
const ILR = (function () {
  "use strict";

  // How the posts are drawn inside the panes (sandboxed: no scripts run, links open in a new tab)
  const ARTICLE_CSS = `
    body { font-family: "Source Serif 4", Georgia, serif; color: #1C2B45; line-height: 1.72;
           font-size: 17px; max-width: 70ch; margin: 0 auto; padding: 28px 30px 60px; background: #fff; }
    h1, h2, h3, h4 { font-family: "Schibsted Grotesk", system-ui, sans-serif; line-height: 1.25; margin: 1.6em 0 .5em; }
    h1 { font-size: 30px; } h2 { font-size: 24px; } h3 { font-size: 19px; }
    p, ul, ol { margin: 0 0 1em; }
    a { color: #2D5BD8; }
    img, video { max-width: 100%; height: auto; }
    table { border-collapse: collapse; width: 100%; font-size: 15px; margin: 1.2em 0; }
    th, td { border: 1px solid #D9DFE8; padding: 7px 9px; text-align: left; vertical-align: top; }
    blockquote { border-left: 3px solid #D9DFE8; margin: 1.2em 0; padding: .1em 1em; color: #55627A; }
    pre, code { font-size: 14px; background: #EEF1F5; border-radius: 4px; }
    pre { padding: 12px; overflow: auto; }`;

  // Lazy-loading plugins (WP Rocket, Elementor, a3, ...) leave a blank placeholder in src and keep the
  // real picture in data-lazy-src / data-src (and the noscript copy is stripped with the page's chrome),
  // so the panes showed empty boxes. Only the preview is fixed: the HTML you copy stays as it was.
  const LAZY = [["data-lazy-src", "src"], ["data-src", "src"], ["data-original", "src"],
                ["data-lazy-srcset", "srcset"], ["data-srcset", "srcset"],
                ["data-lazy-sizes", "sizes"], ["data-sizes", "sizes"]];
  function showImages(body) {
    try {
      const doc = new DOMParser().parseFromString(`<body>${body}</body>`, "text/html");
      doc.querySelectorAll("img, source").forEach((im) => {
        for (const [from, to] of LAZY) {
          const v = im.getAttribute(from);
          if (v && !(to === "sizes" && v === "auto")) im.setAttribute(to, v);
        }
        const src = im.getAttribute("src") || "";
        if (src.startsWith("data:image/svg") && !im.getAttribute("srcset")) im.removeAttribute("src");
        im.removeAttribute("loading");
      });
      return doc.body.innerHTML;
    } catch (_) {
      return body;
    }
  }

  function frameDoc(body, pageUrl) {
    let base = "";
    try { base = pageUrl ? new URL(pageUrl).href : ""; } catch (_) { base = ""; }
    body = showImages(body || "");
    return `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"${base ? ` href="${base.replace(/"/g, "&quot;")}"` : ""}>
      <link href="https://fonts.googleapis.com/css2?family=Schibsted+Grotesk:wght@600;700&family=Source+Serif+4:opsz,wght@8..60,400;8..60,600&display=swap" rel="stylesheet">
      <style>${ARTICLE_CSS}</style></head><body>${body}</body></html>`;
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  // The server may be on Render's free plan: it falls asleep when idle (requests fail for up
  // to a minute while it wakes) and restarts now and then. Requests that fail because the
  // server is unreachable or busy are retried for a while; onWait says so on the screen.
  const TRANSIENT = new Set([0, 408, 425, 429, 500, 502, 503, 504]);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const api = (headers) => async function (path, opts = {}, { retryFor = 120000, onWait = null } = {}) {
    const start = Date.now();
    let wait = 1500;
    for (;;) {
      let res = null, data = {};
      try {
        res = await fetch(path, { ...opts, headers: headers() });
        data = await res.json().catch(() => ({}));
      } catch (_) { res = null; }
      if (res && res.ok) { if (onWait) onWait(false); return data; }
      const status = res ? res.status : 0;
      if (!TRANSIENT.has(status) || Date.now() - start > retryFor) {
        if (onWait) onWait(false);
        const err = new Error(status === 0 ? "Can't reach the server - check your connection and try again."
          : TRANSIENT.has(status) ? "The server isn't answering right now - try again in a minute."
          : data.detail || `The server answered ${status}.`);
        err.status = status;
        throw err;
      }
      if (onWait) onWait(true);
      await sleep(wait);
      wait = Math.min(wait * 1.5, 8000);
    }
  };

  return { el, frameDoc, api };
})();
