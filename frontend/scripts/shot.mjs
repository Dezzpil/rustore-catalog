import { mkdirSync } from "node:fs";
import puppeteer from "puppeteer-core";

const [url, out, width = "1536", height = "1024", wait = ".metrics .metric-value"] = process.argv.slice(2);
mkdirSync(out.slice(0, out.lastIndexOf("/")), { recursive: true });

const browser = await puppeteer.launch({
  executablePath: "/snap/bin/chromium",
  args: ["--no-sandbox", "--disable-gpu", "--hide-scrollbars"],
});
const page = await browser.newPage();
await page.setViewport({ width: Number(width), height: Number(height), deviceScaleFactor: 1 });
await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
await page.waitForSelector(wait, { timeout: 20000 });
await new Promise((r) => setTimeout(r, 1200));
await page.screenshot({ path: out });
const text = await page.evaluate(() => document.body.innerText.slice(0, 400));
await browser.close();
console.log(out, "|", text.replace(/\n+/g, " / ").slice(0, 200));
