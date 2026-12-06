import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1"] });
const p = await b.newPage();
await p.setViewport({ width: 1536, height: 1024 });
await p.goto("http://127.0.0.1:8000/#/monitor", { waitUntil: "networkidle2" });
await new Promise((r) => setTimeout(r, 3500));
console.log(await p.evaluate(() => {
  const pill = document.querySelector(".live-pill");
  const metrics = [...document.querySelectorAll(".metric")].map((m) => m.querySelector(".metric-label").innerText + " = " + m.querySelector(".metric-value").innerText.replace(/\s+/g, " "));
  const chips = [...document.querySelectorAll(".err-chip")].map((c) => ({ t: c.innerText, color: getComputedStyle(c).color, bg: getComputedStyle(c).backgroundColor }));
  const rows = [...document.querySelectorAll(".tasks tbody tr")].slice(0, 3).map((r) => [...r.querySelectorAll("td")].map((td) => td.innerText + "[" + getComputedStyle(td).color + "]"));
  const ev = [...document.querySelectorAll(".event.failed .text")].map((e) => ({ t: e.innerText.slice(0, 70), c: getComputedStyle(e).color }));
  const legend = [...document.querySelectorAll(".legend li")].map((l) => l.innerText.replace(/\s+/g, " "));
  return { pill: pill.innerText + " | " + pill.className + " | " + getComputedStyle(pill).color, metrics, chips, rows, ev, legend };
}));
await p.screenshot({ path: "/tmp/fix/mon-stalled.png" });
await b.close();
