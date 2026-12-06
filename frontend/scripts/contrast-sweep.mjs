// Sweeps rendered text for WCAG contrast against the effective background.
import puppeteer from "puppeteer-core";

const BASE = process.env.BASE ?? "http://127.0.0.1:8000";
const routes = process.argv.slice(2).length ? process.argv.slice(2) : ["monitor", "games", "genres", "stats", "runs", "tags", "analysis"];
const b = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1"],
});
const p = await b.newPage();
await p.setViewport({ width: 1536, height: 1024 });

const scan = () =>
  p.evaluate(() => {
    const lum = (c) => {
      const f = (x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
      const [r, g, bl] = c.map((v) => f(v / 255));
      return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
    };
    const parse = (s) => (s.match(/[\d.]+/g) || [0, 0, 0, 1]).slice(0, 4).map(Number);
    const over = (el) => {
      let acc = null;
      for (let n = el; n && n !== document.documentElement; n = n.parentElement) {
        const [r, g, bl, a] = parse(getComputedStyle(n).backgroundColor);
        if (a === 0) continue;
        if (acc === null) acc = [r, g, bl, a];
        else {
          const k = a;
          acc = [r * k + acc[0] * (1 - k), g * k + acc[1] * (1 - k), bl * k + acc[2] * (1 - k), 1];
        }
        if (a === 1) break;
      }
      return acc ?? [21, 25, 29];
    };
    const bad = [];
    const seen = new Set();
    for (const el of document.querySelectorAll("body *")) {
      const txt = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
      if (!txt) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.opacity === "0") continue;
      const fg = parse(cs.color);
      const bg = over(el);
      const l1 = lum(fg), l2 = lum(bg);
      const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
      const size = parseFloat(cs.fontSize);
      const bold = Number(cs.fontWeight) >= 700;
      const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
      if (ratio < need) {
        const key = cs.color + "|" + cs.fontSize + "|" + (el.className || el.tagName);
        if (seen.has(key)) continue;
        seen.add(key);
        bad.push({ sel: (el.className || el.tagName) + "", size, ratio: +ratio.toFixed(2), need, fg: cs.color, text: el.textContent.trim().slice(0, 24) });
      }
    }
    return bad;
  });

for (const r of routes) {
  await p.goto(`${BASE}/#/${r}`, { waitUntil: "networkidle2" });
  await new Promise((s) => setTimeout(s, 2500));
  const bad = await scan();
  console.log(
    `#${r}:`,
    bad.length ? bad.map((x) => `${x.sel} ${x.size}px ${x.ratio}<${x.need} «${x.text}»`).join(" | ") : "no contrast findings"
  );
}
await p.goto(`${BASE}/#/games?pkg=com.tanksblitz`, { waitUntil: "networkidle2" });
await new Promise((s) => setTimeout(s, 2500));
const drawer = await scan();
console.log(
  "drawer:",
  drawer.length ? drawer.map((x) => `${x.sel} ${x.size}px ${x.ratio}<${x.need} «${x.text}»`).join(" | ") : "no contrast findings"
);
// Шторка разбора открывается только при наличии результата: id передаётся окружением.
if (process.env.ANALYSIS_RESULT) {
  await p.goto(`${BASE}/#/analysis?result=${process.env.ANALYSIS_RESULT}`, { waitUntil: "networkidle2" });
  await new Promise((s) => setTimeout(s, 2500));
  const analysisDrawer = await scan();
  console.log(
    "analysis-drawer:",
    analysisDrawer.length
      ? analysisDrawer.map((x) => `${x.sel} ${x.size}px ${x.ratio}<${x.need} «${x.text}»`).join(" | ")
      : "no contrast findings"
  );
}
await b.close();
