import puppeteer from "puppeteer-core";

const base = "http://127.0.0.1:8000/";
const browser = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--force-device-scale-factor=1"],
});
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024 });
const errors = [];
page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
page.on("console", (m) => m.type() === "error" && errors.push(`console: ${m.text()}`));

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const hash = () => page.evaluate(() => window.location.hash);
const found = () => page.evaluate(() => document.querySelector(".found")?.innerText.replace(/\s+/g, " ") ?? "");
const firstRow = () => page.evaluate(() => document.querySelector(".game-name, .cell-name")?.innerText ?? "");

await page.goto(base + "#/genres", { waitUntil: "networkidle2" });
await wait(1200);
await page.click("table.data tbody tr");
await wait(1200);
console.log("жанр → игры:", await hash(), "|", await found());

await page.click("table.data thead th .sort");
await wait(1200);
console.log("сортировка по названию:", await hash(), "| первая:", await firstRow());

await page.evaluate(() => window.scrollTo(0, 0));
const pagerBefore = await page.evaluate(() => document.querySelector(".pager")?.innerText);
await page.click(".pager button:last-child");
await wait(1200);
console.log("страница:", pagerBefore?.replace(/\s+/g, " "), "→", (await page.evaluate(() => document.querySelector(".pager")?.innerText))?.replace(/\s+/g, " "), "| первая:", await firstRow());

await page.type(".filters input[type=search]", "танки", { delay: 25 });
await wait(1400);
console.log("после поиска:", await hash(), "|", await found(), "| первая:", await firstRow());
console.log("csv href:", await page.evaluate(() => document.querySelector(".list-head .csv-button")?.getAttribute("href")));

await page.click(".filters .btn");
await wait(1400);
await page.click("table.data tbody tr");
await wait(1200);
console.log(" drawer:", await page.evaluate(() => document.querySelector(".drawer h1")?.innerText ?? "нет"), "|", await hash());
await page.keyboard.press("Escape");
await wait(600);
console.log(" drawer закрыт Escape:", await page.evaluate(() => !!document.querySelector(".drawer")));

await page.goto(base + "#/tags", { waitUntil: "networkidle2" });
await wait(1200);
await page.select(".pick", "race");
await wait(1400);
console.log("тематики по жанру:", await found());
await page.click("table.data tbody tr");
await wait(1200);
console.log("тематика → игры:", await hash(), "|", await found());

await page.goto(base + "#/runs", { waitUntil: "networkidle2" });
await wait(1200);
console.log("запуски:", await found(), "|", await page.evaluate(() => document.querySelector("table.data tbody td")?.innerText ?? ""));

await page.goto(base + "#/stats", { waitUntil: "networkidle2" });
await wait(1400);
await page.click(".bar-row");
await wait(1200);
console.log("бар → игры:", await hash(), "|", await found());

console.log(errors.length ? "ОШИБКИ: " + errors.join(" | ") : "ошибок в консоли нет");
await browser.close();
