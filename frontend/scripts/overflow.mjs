import puppeteer from "puppeteer-core";
const browser = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--force-device-scale-factor=1"] });
const page = await browser.newPage();
const BASE = process.env.BASE ?? "http://127.0.0.1:8000";
const sizes = JSON.parse(process.argv[2]);
const routes = process.argv.slice(3).length ? process.argv.slice(3) : ["#/monitor", "#/analysis"];
for (const route of routes) {
  for (const [w, h] of sizes) {
    await page.setViewport({ width: +w, height: +h });
    await page.goto(`${BASE}/${route}`, { waitUntil: "networkidle2" });
    await new Promise((r) => setTimeout(r, 1500));
    const res = await page.evaluate(() => {
      const vw = document.documentElement.clientWidth;
      const out = [];
      for (const el of document.querySelectorAll("body *")) {
        const r = el.getBoundingClientRect();
        if (r.right > vw + 1 || r.width > vw) {
          out.push(`${el.tagName.toLowerCase()}.${(el.className || "").toString().split(" ").join(".")} right=${Math.round(r.right)} w=${Math.round(r.width)}`);
        }
      }
      return { vw, scrollW: document.documentElement.scrollWidth, over: out.slice(0, 14) };
    });
    console.log(`${w}x${h} ${route}: client=${res.vw} scrollW=${res.scrollW} overflow=${res.scrollW > res.vw ? "YES" : "no"}`);
    for (const o of res.over) console.log("   " + o);
  }
}
await browser.close();
