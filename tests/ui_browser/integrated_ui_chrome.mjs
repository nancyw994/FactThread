// Headless Chrome check of web/chat.html against the mock server (integrated_ui_server.py): no network, no model.
// Drives the real page over the Chrome DevTools Protocol (no npm packages: Node's built-in WebSocket).
// Usage: node tests/ui_browser/integrated_ui_chrome.mjs http://127.0.0.1:PORT [SCREENSHOT_DIR]
//   With SCREENSHOT_DIR: desktop and mobile PNGs of the welcome screen, a completed / failure / clarification card and
//   article mode are written there after the checks.
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const BASE = process.argv[2];
const SHOTS = process.argv[3] || "";
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const DBG = 9300 + Math.floor(Math.random() * 500);
const Q = { completed: "Quakeland has a magnitude 8 earthquake every 14 years on average.",
  completed_insufficient: "Quakeland's catalog lists a magnitude 8 earthquake every 14 years on average.",
  no_evidence_acquired: "Nowhereland has a magnitude 9 earthquake every 40 years on average.",
  execution_failure: "Quakeland records a magnitude 8 earthquake roughly every 14 years.",
  clarification_required: "\u201cThis study links two chemicals to a higher risk of disease and demands further investigation.",
  search_unavailable: "Offlineland has a magnitude 7 earthquake every 5 years on average." };
const ARTICLE = Q.completed + "\n\n" + Q.completed_insufficient;
const CJK = /[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]/;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${DBG}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), "ft-chrome-"))}`,
  "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
  "--disable-sync", "--disable-extensions", "about:blank"], { stdio: "ignore" });
let ws, seq = 0;
const pending = new Map();
function send(method, params = {}) { const id = ++seq; ws.send(JSON.stringify({ id, method, params })); return new Promise((res, rej) => pending.set(id, { res, rej })); }
async function evaluate(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 400));
  return r.result.value;
}
async function viewport(mobile) {
  await send("Emulation.setDeviceMetricsOverride", mobile ? { width: 390, height: 844, deviceScaleFactor: 2, mobile: true } : { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
}
async function openChat(fresh) {
  if (fresh) await evaluate("(() => { try { localStorage.clear(); } catch (e) {} return true; })()").catch(() => {});
  await send("Page.navigate", { url: BASE + "/chat" });
  for (let i = 0; i < 100; i++) { await sleep(100); try { if (await evaluate("document.readyState === 'complete' && !!document.getElementById('form')")) break; } catch (e) { /* navigating */ } }
  if (fresh) { await evaluate("(() => { localStorage.clear(); return true; })()"); await send("Page.reload"); await sleep(300);
    for (let i = 0; i < 100; i++) { await sleep(100); try { if (await evaluate("document.readyState === 'complete' && !!document.getElementById('form')")) break; } catch (e) {} } }
}
const LAST = "(() => { const b = document.querySelectorAll('.msg.assistant'); return b[b.length - 1]; })()";
async function submit(text, mode) {
  const before = await evaluate("document.querySelectorAll('.msg.assistant').length");
  await evaluate(`(() => { document.getElementById('mode').value = ${JSON.stringify(mode)}; const i = document.getElementById('input'); i.value = ${JSON.stringify(text)}; document.getElementById('form').requestSubmit(); return true; })()`);
  return before;
}
async function waitCard(before) {
  for (let i = 0; i < 200; i++) {
    await sleep(100);
    const got = await evaluate(`(() => {
      const boxes = document.querySelectorAll('.msg.assistant');
      if (boxes.length <= ${before}) return null;
      const box = boxes[boxes.length - 1];
      const pill = box.querySelector('.card header .pill');
      if (!pill || /In progress/.test(box.textContent)) return null;
      const secs = [...box.querySelectorAll('.card details')];
      const q5 = secs.find((d) => /still uncertain/.test(d.querySelector('summary').textContent));
      const st = box.querySelector('.state');
      return { pill: pill.textContent, pillClass: pill.className, state: st ? st.getAttribute('data-state') : null,
               stateText: st ? st.textContent.slice(0, 400) : "", text: box.innerText,
               parts: [...box.querySelectorAll('.card table.parts tr')].slice(1).map((r) => r.textContent.slice(0, 160)),
               cites: [...box.querySelectorAll('.card blockquote cite')].map((c) => c.textContent),
               q5: q5 ? [...q5.querySelectorAll('li')].map((l) => l.textContent.slice(0, 200)) : [],
               options: [...box.querySelectorAll('.clarify button[data-choice]')].map((b) => b.getAttribute('data-choice')),
               stages: [...box.querySelectorAll('.stages .chip')].map((c) => c.textContent) };
    })()`);
    if (got) return got;
  }
  return null;
}
async function check(text) { return waitCard(await submit(text, "claim")); }
async function article() {
  const before = await submit(ARTICLE, "article");
  for (let i = 0; i < 100; i++) { await sleep(100); if (await evaluate(`(() => { const b = document.querySelectorAll('.msg.assistant'); return b.length > ${before} && !!b[b.length - 1].querySelector('button.primary'); })()`)) break; }
  await evaluate(`(() => { ${LAST}.querySelector('button.primary').click(); return true; })()`);
  for (let i = 0; i < 200; i++) {
    await sleep(100);
    const got = await evaluate(`(() => { const box = ${LAST}; const pills = [...box.querySelectorAll('.card header .pill')].map((p) => p.textContent);
      return pills.length >= 2 && !/Checking…/.test(box.textContent) ? { pills, summary: (box.querySelector('.summary') || {}).textContent || "", text: box.innerText } : null; })()`);
    if (got) return got;
  }
  return null;
}
async function shot(name, whole) {
  // the thread is its own scroller, so cards are shot in the viewport with the card scrolled to the top
  if (!whole) { await evaluate(`(() => { ${LAST}.scrollIntoView({ block: "start" }); return true; })()`); await sleep(150); }
  const r = await send("Page.captureScreenshot", { format: "png" });
  const file = join(SHOTS, name + ".png"); writeFileSync(file, Buffer.from(r.data, "base64")); return file;
}

try {
  let target;
  for (let i = 0; i < 100 && !target; i++) {
    try { const list = await (await fetch(`http://127.0.0.1:${DBG}/json/list`)).json(); target = list.find((t) => t.type === "page"); } catch { await sleep(100); }
  }
  if (!target) throw new Error("chrome did not start");
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && pending.has(d.id)) { const p = pending.get(d.id); pending.delete(d.id); d.error ? p.rej(new Error(d.error.message)) : p.res(d.result); } };
  await send("Runtime.enable");
  await send("Page.enable");
  await viewport(false);
  await openChat(true);
  const results = [];
  for (const [expect, claim] of Object.entries(Q)) results.push({ expect, claim, view: await check(claim) });
  // interactive clarification: pick the attribution reading on the clarification card; it is checked as a new run
  const beforeClar = await evaluate("document.querySelectorAll('.msg.assistant').length");
  const clarBox = beforeClar - 1;
  await evaluate(`(() => { const b = document.querySelectorAll('.msg.assistant')[${clarBox}]; return true; })()`);
  const clarIdx = await evaluate(`(() => { const b = [...document.querySelectorAll('.msg.assistant')]; return b.findIndex((x) => x.querySelector('.clarify')); })()`);
  await evaluate(`(() => { document.querySelectorAll('.msg.assistant')[${clarIdx}].querySelector('.clarify button[data-choice="attribution"]').click(); return true; })()`);
  const clarified = await waitCard(beforeClar);
  results.push({ expect: "clarified_resubmit", claim: "(pick: attribution)", view: clarified });
  results.push({ expect: "article", claim: "(article)", view: await article() });
  const pageText = await evaluate("document.body.textContent");
  results.push({ expect: "english_page", claim: "(whole page)", view: { cjk: (pageText.match(new RegExp(CJK.source, "g")) || []).join("") } });

  const checks = {
    completed: (v) => v && v.state === "verdict" && v.parts.length === 1 && /U1/.test(v.parts[0]) && /Supported/.test(v.parts[0]) && v.cites.some((c) => /ev_[0-9a-f]+ → U1/.test(c)) && v.pill === "Supported" && /\bsupported\b/.test(v.pillClass) && v.cites.some((c) => /Official body/.test(c) && /Cited/.test(c)) && v.q5.some((t) => /Unit U1/.test(t)),
    completed_insufficient: (v) => v && v.state === "uncertain" && /a finished conclusion/.test(v.stateText) && v.pill === "Insufficient evidence" && /insufficient_evidence/.test(v.pillClass) && !/workflow/.test(v.pillClass),
    no_evidence_acquired: (v) => v && v.state === "no_evidence_acquired" && /No evidence acquired/.test(v.stateText) && v.pill === "No evidence acquired (not a conclusion)" && /workflow/.test(v.pillClass) && v.q5.some((t) => /gone\.example/.test(t)),
    execution_failure: (v) => v && v.state === "execution_failure" && /execution failure/.test(v.stateText) && v.pill === "Not finished (execution failure)" && /workflow/.test(v.pillClass) && v.stages.some((s) => /Citation rejected/.test(s)) && !/validation \(\)/.test(v.text),
    search_unavailable: (v) => v && v.state === "search_unavailable" && /Search unavailable/.test(v.stateText) && /search( tavily)?: .*(rate|benched)/.test(v.stateText) && v.pill === "Search unavailable (not a conclusion)" && /workflow/.test(v.pillClass),
    clarification_required: (v) => v && v.state === "clarification_required" && /Clarification needed/.test(v.stateText) && v.pill === "Clarification needed" && /workflow/.test(v.pillClass) && v.q5.some((t) => /Needs your clarification/.test(t)) && v.q5.some((t) => /Reading 2/.test(t)) && v.options.join(",") === "attribution,proposition,answer",
    clarified_resubmit: (v) => v && v.state !== "clarification_required" && /Jane Q\. Public said/.test(v.text),
    article: (v) => v && v.pills.length === 2 && v.pills.includes("Supported") && v.pills.includes("Insufficient evidence") && /2 selected for checking/.test(v.summary),
    english_page: (v) => v && v.cjk === "",
  };
  let ok = true;
  for (const r of results) { r.pass = !!checks[r.expect](r.view); ok = ok && r.pass; if (r.view && r.view.text) r.view.text = r.view.text.slice(0, 400); }
  const shots = [];
  if (SHOTS && ok) {
    for (const mobile of [false, true]) {
      const tag = mobile ? "mobile" : "desktop";
      await viewport(mobile);
      await openChat(true);
      shots.push(await shot(`${tag}_welcome`, true));
      await check(Q.completed); shots.push(await shot(`${tag}_completed_card`));
      await check(Q.execution_failure); shots.push(await shot(`${tag}_failure_card`));
      await check(Q.clarification_required); shots.push(await shot(`${tag}_clarification_card`));
      await article(); shots.push(await shot(`${tag}_article_mode`));
    }
  }
  console.log(JSON.stringify({ ok, results, shots }, null, 1));
  process.exitCode = ok ? 0 : 1;
} catch (e) {
  console.error("browser check failed:", e.message);
  process.exitCode = 2;
} finally {
  try { ws && ws.close(); } catch {}
  chrome.kill("SIGTERM");
}
