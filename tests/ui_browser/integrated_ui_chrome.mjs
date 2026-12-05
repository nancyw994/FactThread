// Headless Chrome check of web/chat.html against the mock 1.1 server (integrated_ui_server.py).
// Drives the real page over the Chrome DevTools Protocol (no npm packages: Node's built-in WebSocket).
// Usage: node tests/ui_browser/integrated_ui_chrome.mjs http://127.0.0.1:PORT
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const BASE = process.argv[2];
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const DBG = 9300 + Math.floor(Math.random() * 500);
const CASES = [
  ["completed", "Quakeland has a magnitude 8 earthquake every 14 years on average."],
  ["completed_insufficient", "Quakeland's catalog lists a magnitude 8 earthquake every 14 years on average."],
  ["no_evidence_acquired", "Nowhereland has a magnitude 9 earthquake every 40 years on average."],
  ["execution_failure", "Quakeland records a magnitude 8 earthquake roughly every 14 years."],
  ["clarification_required", "\u201cThis study links two chemicals to a higher risk of disease and demands further investigation."],
  ["search_unavailable", "Offlineland has a magnitude 7 earthquake every 5 years on average."],
];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${DBG}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), "ft-chrome-"))}`,
  "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
  "--disable-sync", "--disable-extensions", "about:blank"], { stdio: "ignore" });
let ws, seq = 0;
const pending = new Map();
function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((res, rej) => pending.set(id, { res, rej }));
}
async function evaluate(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 400));
  return r.result.value;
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
  await send("Page.navigate", { url: BASE + "/chat" });
  for (let i = 0; i < 100; i++) { if (await evaluate("document.readyState === 'complete' && !!document.getElementById('form')")) break; await sleep(100); }
  const results = [];
  for (const [expect, claim] of CASES) {
    const before = await evaluate("document.querySelectorAll('.msg.assistant').length");
    await evaluate(`(() => { document.getElementById('mode').value = 'claim'; const i = document.getElementById('input'); i.value = ${JSON.stringify(claim)}; document.getElementById('form').requestSubmit(); return true; })()`);
    let got = null;
    for (let i = 0; i < 150 && !got; i++) {
      await sleep(100);
      got = await evaluate(`(() => {
        const boxes = document.querySelectorAll('.msg.assistant');
        if (boxes.length <= ${before}) return null;
        const box = boxes[boxes.length - 1];
        const pill = box.querySelector('.card header .pill');
        if (!pill || /In progress/.test(box.textContent)) return null;
        const secs = [...box.querySelectorAll('.card details')];
        const q5 = secs.find((d) => /still uncertain/.test(d.querySelector('summary').textContent));
        const st = box.querySelector('.state');
        return { pill: pill.textContent, pillClass: pill.className, state: st ? st.getAttribute('data-state') : null,
                 stateText: st ? st.textContent.slice(0, 300) : "",
                 parts: [...box.querySelectorAll('.card table.parts tr')].slice(1).map((r) => r.textContent.slice(0, 160)),
                 quotes: [...box.querySelectorAll('.card blockquote')].map((b) => b.textContent.slice(0, 120)),
                 cites: [...box.querySelectorAll('.card blockquote cite')].map((c) => c.textContent),
                 q5: q5 ? [...q5.querySelectorAll('li')].map((l) => l.textContent.slice(0, 200)) : [],
                 q6: (secs.find((d) => /trusted/.test(d.querySelector('summary').textContent)) || {}).textContent || "",
                 stages: [...box.querySelectorAll('.stages .chip')].map((c) => c.textContent) };
      })()`);
    }
    results.push({ expect, claim, view: got });
  }
  const checks = {
    completed: (v) => v && v.state === "verdict" && v.parts.length === 1 && /U1/.test(v.parts[0]) && /Supported/.test(v.parts[0]) && v.cites.some((c) => /ev_[0-9a-f]+ → U1/.test(c)) && v.pill === "Supported" && /\bsupported\b/.test(v.pillClass) && v.cites.some((c) => /官方机构/.test(c) && /Cited/.test(c)) && v.q5.some((t) => /核查单元 U1/.test(t)),
    completed_insufficient: (v) => v && v.state === "uncertain" && /a finished conclusion/.test(v.stateText) && v.pill === "Insufficient evidence" && /insufficient_evidence/.test(v.pillClass) && !/workflow/.test(v.pillClass),
    no_evidence_acquired: (v) => v && v.state === "no_evidence_acquired" && /No evidence acquired/.test(v.stateText) && v.pill === "未取得证据（不是结论）" && /workflow/.test(v.pillClass) && v.pill !== "证据不足" && v.q5.some((t) => /gone\.example/.test(t)),
    execution_failure: (v) => v && v.state === "execution_failure" && /execution failure/.test(v.stateText) && v.pill === "未完成（执行失败）" && /workflow/.test(v.pillClass) && v.stages.some((s) => /引用未通过/.test(s)),
    search_unavailable: (v) => v && v.state === "search_unavailable" && /Search unavailable/.test(v.stateText) && /search( tavily)?: .*(rate|benched)/.test(v.stateText) && v.pill === "搜索不可用（不是结论）" && /workflow/.test(v.pillClass) && v.pill !== "证据不足",
    clarification_required: (v) => v && v.state === "clarification_required" && /Clarification needed/.test(v.stateText) && v.pill === "需要澄清" && /workflow/.test(v.pillClass) && v.q5.some((t) => /需要你澄清/.test(t)) && v.q5.some((t) => /理解二/.test(t)),
  };
  let ok = true;
  for (const r of results) { r.pass = !!checks[r.expect](r.view); ok = ok && r.pass; }
  console.log(JSON.stringify({ ok, results }, null, 1));
  process.exitCode = ok ? 0 : 1;
} catch (e) {
  console.error("browser check failed:", e.message);
  process.exitCode = 2;
} finally {
  try { ws && ws.close(); } catch {}
  chrome.kill("SIGTERM");
}
