import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--force-device-scale-factor=1"] });
const p = await b.newPage();
for (const [w, h] of JSON.parse(process.argv[2])) {
  await p.setViewport({ width: +w, height: +h });
  for (const route of JSON.parse(process.argv[3])) {
    await p.goto("http://127.0.0.1:8000/" + route, { waitUntil: "networkidle2" });
    await new Promise((r) => setTimeout(r, 1200));
    const res = await p.evaluate(() => {
      const out = [];
      for (const el of document.querySelectorAll(".table-wrap, .rows, .events, .kpis, .props, .d-grid, .tiles, .list-head, .filters")) {
        if (el.scrollWidth > el.clientWidth + 1) out.push(`${el.className}: content ${el.scrollWidth} > box ${el.clientWidth}`);
        for (const kid of el.querySelectorAll("*")) {
          const r = kid.getBoundingClientRect();
          if (r.right > el.getBoundingClientRect().right + 1 && kid.textContent.trim()) {
            out.push(`  ↳ ${kid.tagName}.${kid.className} "${kid.textContent.trim().slice(0, 28)}" right=${Math.round(r.right)} > ${Math.round(el.getBoundingClientRect().right)}`);
            break;
          }
        }
      }
      return out;
    });
    console.log(`${w} ${route}: ${res.length ? res.join(" | ") : "clean"}`);
  }
}
await b.close();
