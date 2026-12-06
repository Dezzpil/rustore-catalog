// Проверка исправлений после ревью: честность чисел, обрезки, контраст, фокус шторки.
import { mkdirSync } from "node:fs";
import puppeteer from "puppeteer-core";

const CHROME = "/snap/bin/chromium";
const BASE = process.env.BASE ?? "http://127.0.0.1:8000";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
mkdirSync("/tmp/fix", { recursive: true });

const browser = await puppeteer.launch({
  executablePath: CHROME,
  args: ["--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1"],
});
const page = await browser.newPage();

async function open(route, w, h) {
  await page.setViewport({ width: w, height: h });
  await page.goto(`${BASE}/#${route}`, { waitUntil: "networkidle2" });
  await sleep(2500);
}

// 1. Темп: два замера с интервалом 4 с + сверка с API
await open("monitor", 1536, 1024);
const grab = () =>
  page.evaluate(() => {
    const m = document.querySelectorAll(".metric")[0];
    const v = m.querySelector(".metric-value");
    const d = m.querySelector(".delta");
    return {
      text: v.innerText.replace(/\s+/g, " ").trim(),
      delta: d ? d.innerText : "нет",
      deltaColor: d ? getComputedStyle(d).color : "—",
      pill: (() => {
        const p = document.querySelector(".live-pill");
        return { cls: p.className, text: p.innerText, color: getComputedStyle(p).color };
      })(),
    };
  });
const a = await grab();
await sleep(4000);
const b = await grab();
const api = await (await fetch(`${BASE}/api/live`)).json();
console.log("rate@t1", a.text, "|", JSON.stringify(a.delta), a.deltaColor);
console.log("rate@t2", b.text, "|", JSON.stringify(b.delta), b.deltaColor);
console.log("api avg15", api.rate.avg15, "prev", api.rate.avg15_prev, "current(незакрытая)", api.rate.current, "idle", api.idle_seconds);

// 2. Лента: подпись у running-задачи
const feed = await page.evaluate(() =>
  [...document.querySelectorAll(".event")].slice(0, 6).map((e) => ({
    st: e.className,
    txt: e.querySelector(".text").innerText.replace(/\s+/g, " "),
    color: getComputedStyle(e.querySelector(".text")).color,
  }))
);
console.log("feed", JSON.stringify(feed, null, 0));

// 3. Обрезки: плитки, строки жанров, таблица задач
const clips = await page.evaluate(() => {
  const cards = document.querySelector(".cards");
  const tiles = [...document.querySelectorAll(".tile")];
  const last = tiles.at(-1);
  const rows = document.querySelector(".rows");
  const dash = document.querySelector(".tasks td.muted") || document.querySelector(".tasks td.err");
  return {
    tileCount: tiles.length,
    tileBottomVsPanel: last && cards ? Math.round(last.getBoundingClientRect().bottom - cards.getBoundingClientRect().bottom) : null,
    rowsClip: rows ? rows.scrollHeight - rows.clientHeight : null,
    tasksScrollClip: (() => {
      const w = document.querySelector(".tasks .table-wrap");
      return w ? w.scrollHeight - w.clientHeight : null;
    })(),
    dashClass: dash ? dash.className + " " + getComputedStyle(dash).color : "нет",
    errChips: document.querySelectorAll(".err-chip").length,
  };
});
console.log("clips", JSON.stringify(clips));

// 4. Кадры
for (const [w, h] of [[1536, 1024], [1000, 900], [900, 800]]) {
  await open("monitor", w, h);
  await page.screenshot({ path: `/tmp/fix/mon-${w}.png`, fullPage: false });
}
await page.setViewport({ width: 1536, height: 1024 });

// 5. Пустая выборка: CSV-кнопка и шторка (фокус + role)
await page.goto(`${BASE}/#/games?pkg=${encodeURIComponent("com.tanksblitz")}`, { waitUntil: "networkidle2" });
await sleep(2000);
console.log(
  "drawer",
  await page.evaluate(() => {
    const d = document.querySelector(".drawer");
    return d ? { role: d.getAttribute("role"), modal: d.getAttribute("aria-modal"), focus: document.activeElement?.className } : "нет";
  })
);
await page.screenshot({ path: "/tmp/fix/drawer.png" });
await page.keyboard.press("Escape");
await sleep(400);
await page.goto(`${BASE}/#/games?q=${encodeURIComponent("qwertyzzznoresult")}`, { waitUntil: "networkidle2" });
await sleep(1800);
console.log(
  "empty-csv",
  await page.evaluate(() => {
    const c = document.querySelector(".csv-button");
    return { cls: c.className, href: c.getAttribute("href"), color: getComputedStyle(c).color };
  })
);
await page.screenshot({ path: "/tmp/fix/games-empty.png" });

// 6. Вкладка «Разбор»: полоса метрик, честные пустые состояния, ширина страницы
await open("/analysis", 1536, 1024);
console.log(
  "analysis",
  JSON.stringify(
    await page.evaluate(() => ({
      tabs: [...document.querySelectorAll(".tab")].map((t) => t.textContent.trim()),
      metrics: [...document.querySelectorAll(".analysis .metric-value")].map((m) => m.textContent.trim()),
      notes: [...document.querySelectorAll(".analysis .note")].map((n) => n.textContent.trim()),
      empties: [...document.querySelectorAll(".analysis td.empty, .analysis .device-list .empty")].map((e) => e.textContent.trim()),
      rows: document.querySelectorAll(".analysis table.data tbody tr").length,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    }))
  )
);
await page.screenshot({ path: "/tmp/fix/analysis.png" });
if (process.env.ANALYSIS_RESULT) {
  await page.goto(`${BASE}/#/analysis?result=${process.env.ANALYSIS_RESULT}`, { waitUntil: "networkidle2" });
  await sleep(2000);
  console.log(
    "analysis-drawer",
    await page.evaluate(() => {
      const d = document.querySelector(".drawer");
      return d
        ? {
            role: d.getAttribute("role"),
            modal: d.getAttribute("aria-modal"),
            focus: document.activeElement?.className,
            shots: document.querySelectorAll(".shot").length,
            suppressed: document.querySelectorAll(".noicon.frame").length,
            mechanics: [...document.querySelectorAll(".drawer .chips-line .chip")].map((c) => c.textContent.trim()),
          }
        : "нет";
    })
  );
  await page.screenshot({ path: "/tmp/fix/analysis-drawer.png" });
}

await browser.close();
