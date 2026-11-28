// Slice 15 UI smoke: drives /article in headless Chrome against stub backends (no network, no model):
// extract -> check -> follow-up -> report header/filter/export, then axe on that state.
// Setup as scripts/a11y_audit.mjs (axe-core + puppeteer-core in /tmp/a11y). Run:
//   .venv/bin/python scripts/article_ui_serve.py &    # stub server on :8199 for 120 s
//   node scripts/article_ui_smoke.mjs
import { createRequire } from "node:module";
const require = createRequire("/tmp/a11y/node_modules/");
const puppeteer = require("puppeteer-core");
const axeSource = require("fs").readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const browser = await puppeteer.launch({ executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", headless: true, args: ["--no-first-run"] });
const page = await browser.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("dialog", async (d) => { await d.accept(""); });
await page.goto("http://127.0.0.1:8199/article", { waitUntil: "networkidle0" });
await page.type("#article", "RFC 2606 reserves example.com for documentation. In my view this is the most sensible policy ever written. Commentators expect the registry to grow next year.");
await page.click("#extract");
await page.waitForSelector("#list article", { timeout: 8000 });
await page.click("#run");
await page.waitForSelector("#cards article .followups button", { timeout: 8000 });
await new Promise(r => setTimeout(r, 800));
const buttons = await page.$$eval("#cards .followups button", (b) => b.map((x) => x.textContent + ":" + x.disabled));
console.log("buttons", JSON.stringify(buttons));
await page.$$eval("#cards .followups button", (b) => b.find((x) => x.textContent === "对比证据").click());
await page.waitForSelector(".followup-item", { timeout: 8000 });
await new Promise(r => setTimeout(r, 800));
console.log("followup", await page.$eval(".followup-item", (e) => e.textContent.slice(0, 160)));
console.log("report", await page.$eval("#report-head", (e) => e.hidden + " " + e.textContent.slice(0, 200)));
console.log("export", await page.$eval("#export-md", (e) => e.hidden + " " + e.getAttribute("href")));
await page.select("#filter", "refuted");
console.log("filtered hidden", await page.$$eval("#cards article", (a) => a.map((x) => x.hidden)));
await page.select("#filter", "all");
await page.evaluate(axeSource);
const r = await page.evaluate(async () => await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a","wcag2aa","wcag21a","wcag21aa","best-practice"] } }));
console.log("axe violations", JSON.stringify(r.violations.map((v) => [v.id, v.nodes.length, v.nodes[0].target.join(" ")])));
console.log("pageerrors", JSON.stringify(errors));
await page.screenshot({ path: "/tmp/article_ui_smoke.png", fullPage: true });
await browser.close();
