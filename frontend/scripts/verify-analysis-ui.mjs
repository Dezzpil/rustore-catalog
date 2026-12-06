// Шторки разбора: карточка игры поверх разбора, просмотр кадра, ссылка в строке результатов.
import { mkdirSync } from "node:fs";
import puppeteer from "puppeteer-core";

const BASE = process.env.BASE ?? "http://127.0.0.1:8000";
const out = process.argv[2] ?? "/tmp/shots";
mkdirSync(out, { recursive: true });

const browser = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--disable-gpu", "--hide-scrollbars"],
});
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024, deviceScaleFactor: 1 });
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("response", (r) => {
  if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`);
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const drawers = () => page.$$eval(".drawer", (els) => els.map((el) => el.querySelector("h1")?.textContent?.trim() ?? null));
const hash = () => page.evaluate(() => window.location.hash);

await page.goto(`${BASE}/#/analysis`, { waitUntil: "networkidle2", timeout: 30000 });
await page.waitForSelector(".results tbody tr", { timeout: 20000 });
const rowLink = await page.$eval(".results tbody tr:first-child .row-link", (el) => el.textContent?.trim() ?? null);

// 1. Строка результата открывает разбор.
await page.click(".results tbody tr:first-child td:nth-child(2)");
await page.waitForSelector(".drawer", { timeout: 15000 });
await sleep(800);
const analysisTitle = (await drawers())[0];
const gameBtn = await page.$eval(".drawer .d-actions .btn", (el) => el.textContent?.trim() ?? null);
await page.screenshot({ path: `${out}/ui-analysis-drawer.png` });

// 2. Кнопка «Карточка игры» открывает карточку поверх разбора, Escape закрывает только её.
await page.click(".drawer .d-actions .btn");
await page.waitForFunction(() => document.querySelectorAll(".drawer").length === 2, { timeout: 15000 });
await sleep(1200);
const stacked = await drawers();
const hashWithGame = await hash();
const gameButtons = await page.$$eval(".drawer:last-of-type .d-actions .btn", (els) =>
  els.map((el) => el.textContent?.trim() ?? null)
);
await page.screenshot({ path: `${out}/ui-game-over-analysis.png` });
await page.keyboard.press("Escape");
await sleep(700);
const afterEscape = await drawers();
const hashAfterEscape = await hash();

// 3. Просмотр кадра: открывается, листается, Escape возвращает в шторку.
await page.waitForSelector(".shot-open", { timeout: 15000 });
await page.click(".shot-open");
await page.waitForSelector(".shot-viewer img", { timeout: 15000 });
await sleep(1500);
const viewer = await page.$eval(".shot-viewer img", (el) => ({
  naturalWidth: el.naturalWidth,
  naturalHeight: el.naturalHeight,
  rect: el.getBoundingClientRect().height,
}));
const first = await page.$eval(".shot-viewer-bar .mono", (el) => el.textContent?.trim() ?? null);
const counter = await page.$eval(".shot-viewer-bar .dim", (el) => el.textContent?.trim() ?? null);
await page.screenshot({ path: `${out}/ui-shot-viewer.png` });
await page.keyboard.press("ArrowRight");
await sleep(1200);
const second = await page.$eval(".shot-viewer-bar .mono", (el) => el.textContent?.trim() ?? null);
await page.keyboard.press("Escape");
await sleep(500);
const viewerAfter = (await page.$(".shot-viewer")) !== null;
const drawersAfterViewer = await drawers();

// 4. Закрываем разбор и открываем карточку игры прямо из строки.
await page.keyboard.press("Escape");
await sleep(600);
const noDrawers = await drawers();
await page.click(".results tbody tr:first-child .row-link");
await page.waitForSelector(".drawer", { timeout: 15000 });
await sleep(1000);
const rowOpened = await drawers();
const rowHash = await hash();

console.log(
  JSON.stringify(
    {
      rowLink,
      analysisTitle,
      gameBtn,
      stacked,
      hashWithGame,
      gameButtons,
      afterEscape,
      hashAfterEscape,
      viewer,
      first,
      counter,
      second,
      viewerAfter,
      drawersAfterViewer,
      noDrawers,
      rowOpened,
      rowHash,
      errors,
    },
    null,
    2
  )
);
await browser.close();
