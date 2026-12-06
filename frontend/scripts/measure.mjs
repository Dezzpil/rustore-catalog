import puppeteer from "puppeteer-core";

const url = process.argv[2] ?? "http://127.0.0.1:8000/";
const browser = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--disable-gpu"],
});
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024 });
await page.goto(url, { waitUntil: "domcontentloaded" });
await page.waitForSelector(".metrics .metric-value");
await new Promise((r) => setTimeout(r, 1500));
const rects = await page.evaluate(() => {
  const sel = [
    ".top-bar", ".wordmark", ".nav-tabs", ".tab.active", ".live-pill", ".run-chip", ".csv-button",
    ".metrics", ".metric-label", ".metric-value", ".genres", ".row-head", ".row", ".legend",
    ".feed", ".feed .panel-title", ".pause", ".cards", ".tile", ".tile img", ".tasks", ".tasks th", ".tasks td", ".pill",
  ];
  const out = {};
  for (const s of sel) {
    const el = document.querySelector(s);
    if (!el) continue;
    const r = el.getBoundingClientRect();
    out[s] = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  }
  return out;
});
console.log(JSON.stringify(rects, null, 1));
await browser.close();
