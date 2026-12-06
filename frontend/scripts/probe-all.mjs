import puppeteer from "puppeteer-core";
const browser = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox","--disable-dev-shm-usage","--hide-scrollbars","--force-device-scale-factor=1"] });
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024 });
const BASE = process.env.BASE ?? "http://127.0.0.1:8000";
const ROUTES = ["#/monitor", "#/games", "#/genres", "#/tags", "#/stats", "#/runs", "#/analysis"];
const urls = process.argv[2] ? [process.argv[2]] : ROUTES.map((r) => `${BASE}/${r}`);
const sel = process.argv[3] ?? ".metric-value, table th";
for (const url of urls) {
  await page.goto(url, { waitUntil: "networkidle2" });
  await new Promise(r => setTimeout(r, 1200));
  console.log(url, JSON.stringify(await page.evaluate((sel) => [...document.querySelectorAll(sel)].map(e => { const r = e.getBoundingClientRect(); const t = e.closest('table'); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height), e.textContent.trim().slice(0,14), getComputedStyle(e).fontSize, getComputedStyle(e).textTransform, t ? getComputedStyle(t).tableLayout : null, t ? t.parentElement.className : null]; }), sel)));
}
await browser.close();
