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

})();
