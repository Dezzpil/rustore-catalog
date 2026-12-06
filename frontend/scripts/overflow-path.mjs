import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "/snap/bin/chromium", args: ["--no-sandbox", "--disable-dev-shm-usage", "--hide-scrollbars", "--force-device-scale-factor=1"] });
const p = await b.newPage();
await p.setViewport({ width: +process.argv[2], height: +process.argv[3] });
await p.goto("http://127.0.0.1:8000/" + process.argv[4], { waitUntil: "networkidle2" });
await new Promise((r) => setTimeout(r, 1500));
console.log(
  JSON.stringify(
    await p.evaluate(() => {
      const vw = document.documentElement.clientWidth;
      const path = (el) => {
        const a = [];
        while (el && el !== document.body) {
          a.unshift(el.tagName.toLowerCase() + "." + (el.className || "").toString());
          el = el.parentElement;
        }
        return a.join(" > ");
      };
      return [...document.querySelectorAll("body *")]
        .filter((e) => e.getBoundingClientRect().right > vw + 1)
        .slice(0, 8)
        .map((e) => path(e) + "  ::  " + e.textContent.trim().slice(0, 50));
    }),
    null,
    1,
  ),
);
await b.close();
