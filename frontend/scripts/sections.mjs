import puppeteer from "puppeteer-core";

const base = "http://127.0.0.1:8000/";
const routes = process.argv.slice(2);
const browser = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--force-device-scale-factor=1"],
});
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024 });
const problems = [];
page.on("console", (m) => ["error", "warning"].includes(m.type()) && problems.push(`${m.type()}: ${m.text()}`));
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
page.on("requestfailed", (r) => problems.push(`requestfailed: ${r.url()} ${r.failure()?.errorText}`));

await page.goto(base, { waitUntil: "networkidle2" });

for (const route of routes) {
  problems.length = 0;
  await page.evaluate((h) => {
    window.location.hash = h;
  }, route);
  await new Promise((r) => setTimeout(r, 1400));
  const name = route.replace(/[^a-z0-9]/gi, "_").slice(0, 40) || "root";
  const file = `.impeccable/review/section-${name}.png`;
  await page.screenshot({ path: file });
  const text = await page.evaluate(() => document.body.innerText.replace(/\s+/g, " ").slice(0, 220));
  const counts = await page.evaluate(() => ({
    rows: document.querySelectorAll("table.data tbody tr").length,
    bars: document.querySelectorAll(".bar-row").length,
    tiles: document.querySelectorAll(".tile").length,
    drawer: !!document.querySelector(".drawer"),
  }));
  console.log(`${route} -> ${file} rows=${counts.rows} bars=${counts.bars} drawer=${counts.drawer}\n  ${text}\n  ${problems.length ? "PROBLEMS: " + problems.join(" | ") : "no console errors"}`);
}
await browser.close();
