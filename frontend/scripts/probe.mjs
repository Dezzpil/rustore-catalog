import puppeteer from "puppeteer-core";
const browser = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox","--disable-dev-shm-usage","--hide-scrollbars","--force-device-scale-factor=1"] });
const page = await browser.newPage();
await page.setViewport({ width: 1536, height: 1024 });
await page.goto(process.argv[2], { waitUntil: "networkidle2" });
await new Promise(r => setTimeout(r, 1200));
const res = await page.evaluate((sel) => {
  const el = document.querySelector(sel);
  if (!el) return "not found";
  const cs = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  return { rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)], display: cs.display, w: cs.width, parent: getComputedStyle(el.parentElement).display, parentRect: (()=>{const p=el.parentElement.getBoundingClientRect();return [Math.round(p.x),Math.round(p.y),Math.round(p.width),Math.round(p.height)];})() };
}, process.argv[3]);
console.log(JSON.stringify(res));
await browser.close();
