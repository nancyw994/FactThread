// Slice 14 accessibility audit: axe-core (MPL-2.0) in headless Chrome against the local pages.
// Dev tooling only, not a runtime dependency. Install outside the repo:
//   mkdir -p /tmp/a11y && cd /tmp/a11y && npm init -y && npm i axe-core@4.10.2 puppeteer-core@23.11.1
// Run (server on a scratch data dir, see docs/deployment.md):
//   NODE_PATH=/tmp/a11y/node_modules node scripts/a11y_audit.mjs http://127.0.0.1:8199 > out.json
import { createRequire } from "node:module";
const require = createRequire(process.env.NODE_PATH ? process.env.NODE_PATH + "/" : import.meta.url);
const puppeteer = require("puppeteer-core");
const axeSource = require("fs").readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const base = process.argv[2] || "http://127.0.0.1:8199";
const chrome = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const browser = await puppeteer.launch({ executablePath: chrome, headless: true, args: ["--no-first-run"] });
const out = { base, axe: null, pages: {} };
for (const path of ["/chat", "/article", "/check"]) {
  for (const scheme of ["light", "dark"]) {
    const page = await browser.newPage();
    await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: scheme }]);
    await page.goto(base + path, { waitUntil: "networkidle0" });
    await page.evaluate(axeSource);
    const result = await page.evaluate(async () =>
      await window.axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"] } }));
    out.axe = result.testEngine.version;
    out.pages[`${path} (${scheme})`] = {
      violations: result.violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length,
        targets: v.nodes.slice(0, 5).map((n) => n.target.join(" ")) })),
      passes: result.passes.length,
      incomplete: result.incomplete.map((v) => ({ id: v.id, nodes: v.nodes.length,
        reasons: [...new Set(v.nodes.flatMap((n) => n.any.map((c) => c.message)))].slice(0, 3) })),
    };
    await page.close();
  }
}
await browser.close();
console.log(JSON.stringify(out, null, 2));
