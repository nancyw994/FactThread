/* FactThread brand behaviour for web/chat.html: (1) collapsible sidebar rail, (2) welcome-screen hero.
   DOM nodes are built with createElement only; the symbol is the .ft-mark component from brand.css. Storage key: factthread.sidebar. */
(() => {
  "use strict";
  const KEY = "factthread.sidebar";
  const body = document.body;
  const toggle = document.getElementById("ft-collapse");
  function setCollapsed(on) {
    body.classList.toggle("ft-collapsed", on);
    if (toggle) {
      toggle.setAttribute("aria-expanded", String(!on));
      toggle.setAttribute("aria-label", on ? "Expand sidebar" : "Collapse sidebar");
      toggle.title = toggle.getAttribute("aria-label");
      toggle.textContent = on ? "\u00bb" : "\u00ab";
    }
    try { localStorage.setItem(KEY, on ? "collapsed" : "expanded"); } catch (e) { /* storage blocked */ }
  }
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch (e) { /* storage blocked */ }
  if (toggle) { setCollapsed(saved === "collapsed"); toggle.addEventListener("click", () => setCollapsed(!body.classList.contains("ft-collapsed"))); }

  function hero() {
    const mark = document.createElement("span"); mark.className = "ft-mark"; mark.setAttribute("aria-hidden", "true");
    const name = document.createElement("div"); name.className = "ft-hero-name"; name.textContent = "FactThread";
    const tag = document.createElement("div"); tag.className = "ft-hero-tag"; tag.textContent = "Follow the evidence.";
    const box = document.createElement("div"); box.className = "ft-hero";
    box.append(mark, name, tag);
    return box;
  }
  const col = document.getElementById("col");
  function ensureHero() {
    const empty = col && col.querySelector(".empty");
    if (empty && !empty.querySelector(".ft-hero")) empty.prepend(hero());
  }
  if (col) { ensureHero(); new MutationObserver(ensureHero).observe(col, { childList: true }); }
})();
