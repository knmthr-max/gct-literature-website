// エビデンスマップと、文献一覧の「検索語・発行年・例数の引き継ぎ」を、実際のブラウザで確かめる。
//
//   npm run build:search && npm run check:map
//
// 確認すること: 一覧の発行年・例数の範囲がデータの件数どおりに絞り込める(URLにも入り、直接開いても再現)/ 検索語がURLに入る /
// 一覧の「エビデンスマップ」リンクが絞り込みを引き継ぐ / マップのセルの数字 = データの集計 / セルをクリックした先の一覧の件数 = セルの数字 /
// 検索語・絞り込みを引き継いだマップの対象件数 = 一覧の件数 / 軸の入れ替え・対数と線形の切り替え / 基礎研究の列が無い。
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright";
import { buildMatrix, inScope, readScope } from "../assets/evidence-map-lib.js";

const root = path.resolve(process.argv[2] || ".");
const list = JSON.parse(fs.readFileSync(path.join(root, "search/list.json"), "utf8"));
const types = { ".html": "text/html", ".js": "text/javascript", ".json": "application/json", ".css": "text/css", ".wasm": "application/wasm" };
const server = http.createServer((req, res) => {
  const file = path.join(root, decodeURIComponent(new URL(req.url, "http://x").pathname).replace(/\/$/, "/index.html"));
  if (!file.startsWith(root) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404).end(); return; }
  res.writeHead(200, { "content-type": types[path.extname(file)] || "application/octet-stream" }).end(fs.readFileSync(file));
});
await new Promise((resolve) => server.listen(0, resolve));
const base = `http://localhost:${server.address().port}`;
const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});

let failed = 0;
const check = (name, actual, expected) => {
  const ok = JSON.stringify(actual) === JSON.stringify(expected);
  if (!ok) { failed++; console.error(`NG: ${name}\n  実際: ${JSON.stringify(actual)}\n  期待: ${JSON.stringify(expected)}`); }
  else console.log(`OK: ${name}`);
};
const num = (text) => Number((text.match(/^([\d,]+)/)?.[1] ?? "NaN").replace(/,/g, ""));
async function openList(search = "") {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`${base}/index.html${search}`);
  await page.waitForSelector(".paper-card");
  await page.waitForFunction(() => !document.body.classList.contains("loading-full"), null, { timeout: 120000 });
  return { page, errors };
}
const waitShown = (page, x) => page.waitForFunction((v) => Number(document.querySelector("#result-count").innerText.match(/^([\d,]+)/)?.[1].replace(/,/g, "")) === v, x, { timeout: 20000 }).catch(() => {});
const shown = async (page) => num(await page.locator("#result-count").innerText());
async function openMap(search) {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`${base}/evidence-map.html${search}`);
  await page.waitForSelector("table.heat, .map-wrap .empty-message", { timeout: 60000 });
  return { page, errors };
}
const targetCount = async (page) => num((await page.locator("#scope-text").innerText()).replace(/^集計の対象:\s*/, ""));

// --- 文献一覧: 発行年・例数の範囲、検索語のURL ---
{
  const { page, errors } = await openList();
  await page.fill("#year-from", "2020");
  await page.fill("#year-to", "2022");
  const byYear = list.filter((p) => p.year >= 2020 && p.year <= 2022);
  await waitShown(page, byYear.length);
  check("発行年 2020〜2022: 件数 = データの件数", await shown(page), byYear.length);
  check("発行年の範囲がURLに入る", new URL(page.url()).searchParams.get("yf") + "-" + new URL(page.url()).searchParams.get("yt"), "2020-2022");
  await page.fill("#n-min", "11");
  await page.fill("#n-max", "50");
  const byBoth = byYear.filter((p) => p.attrs?.n >= 11 && p.attrs?.n <= 50);
  await waitShown(page, byBoth.length);
  check("さらに例数 11〜50: 件数 = データの件数(例数が不明の論文は除く)", await shown(page), byBoth.length);
  check("エビデンスマップのリンクが、絞り込みを引き継ぐ", (await page.locator("#map-link").getAttribute("href")).includes("yf=2020&yt=2022&nmin=11&nmax=50"), true);
  await page.click("#range-clear");
  await waitShown(page, list.length);
  check("範囲を解除: 全件に戻る", await shown(page), list.length);
  await page.fill("#search-box", "seminoma");
  await page.waitForFunction(() => new URL(location.href).searchParams.get("q") === "seminoma", null, { timeout: 10000 }).catch(() => {});
  check("検索語がURLに入る", new URL(page.url()).searchParams.get("q"), "seminoma");
  check("ページのエラーなし", errors, []);
  await page.close();
}
{
  const { page } = await openList("?yf=2020&yt=2022&nmin=11&nmax=50");
  const expected = list.filter((p) => p.year >= 2020 && p.year <= 2022 && p.attrs?.n >= 11 && p.attrs?.n <= 50).length;
  await waitShown(page, expected);
  check("範囲のURLを直接開く: 件数が再現し、入力欄にも入る", [await shown(page), await page.inputValue("#year-from"), await page.inputValue("#n-max")], [expected, "2020", "50"]);
  await page.close();
}
{
  const { page } = await openList("?q=seminoma");
  const n = await shown(page);
  check("検索語のURLを直接開く: 検索語が入力欄に入り、件数が全件より少ない", [await page.inputValue("#search-box"), n > 0 && n < list.length], ["seminoma", true]);
  const mapHref = await page.locator("#map-link").getAttribute("href");
  const map = await openMap(mapHref.replace("evidence-map.html", ""));
  check("検索語を引き継いだマップの対象件数 = 一覧の件数", await targetCount(map.page), n);
  check("検索語がマップの対象に表示される", (await map.page.locator("#scope-chips").innerText()).includes("検索語: seminoma"), true);
  await map.page.close();
  await page.close();
}

// --- エビデンスマップ ---
{
  const { page, errors } = await openMap("?x=design&y=th");
  const m = buildMatrix(list, "design", "th");
  check("対象 = 全件", await targetCount(page), list.length);
  const headers = await page.locator("table.heat thead th").allInnerTexts();
  check("基礎研究の列が無い", headers.some((t) => t.includes("基礎")), false);
  // セルの数字 = データの集計(行 手術 × 列 観察研究)
  const row = page.locator("table.heat tbody tr", { has: page.locator('th:has-text("手術")') }).first();
  const col = (await page.locator("table.heat thead th").allInnerTexts()).findIndex((t) => t.startsWith("観察研究"));
  const cellText = await row.locator("td").nth(col - 1).innerText();
  check("セル(手術 × 観察研究)の数字 = データの集計", num(cellText), m.cells.get("観察研究|surgery"));

  // セルをクリック → 一覧の件数 = セルの数字
  await row.locator("td").nth(col - 1).locator("a").click();
  await page.waitForSelector(".paper-card");
  await page.waitForFunction(() => !document.body.classList.contains("loading-full"), null, { timeout: 120000 });
  const expected = m.cells.get("観察研究|surgery");
  await waitShown(page, expected);
  check("セルをクリックした先の一覧の件数 = セルの数字", await shown(page), expected);
  check("ページのエラーなし", errors, []);
  await page.close();
}
{
  // 発行年 × 例数 のセルからも、一覧へ飛べて件数が一致する
  const { page } = await openMap("?x=year&y=n");
  const m = buildMatrix(list, "year", "n");
  const [key, count] = [...m.cells.entries()].filter(([k]) => k.endsWith("|11-50")).sort((a, b) => b[1] - a[1])[0];
  const [yearKey] = key.split("|");
  const colIndex = m.xs.findIndex((c) => c.key === yearKey);
  const rowIndex = m.ys.findIndex((c) => c.key === "11-50");
  await page.locator("table.heat tbody tr").nth(rowIndex).locator("td").nth(colIndex).locator("a").click();
  await page.waitForSelector(".paper-card");
  await page.waitForFunction(() => !document.body.classList.contains("loading-full"), null, { timeout: 120000 });
  await waitShown(page, count);
  check("発行年 × 例数のセル → 一覧の件数 = セルの数字", await shown(page), count);
  await page.close();
}
{
  // 絞り込みを引き継ぐ(臨床 + 部位=精巣): 対象件数 = 一覧と同じ規則での件数
  const search = "?kubun=clinical&f_si=testis";
  const { page } = await openMap(search + "&x=hi&y=th");
  const scope = readScope(search);
  check("絞り込みを引き継いだマップの対象件数", await targetCount(page), list.filter((p) => inScope(p, scope)).length);
  await page.click("#swap");
  check("軸の入れ替え: URLの x と y が入れ替わる", [new URL(page.url()).searchParams.get("x"), new URL(page.url()).searchParams.get("y")], ["th", "hi"]);
  await page.check('input[name="scale"][value="linear"]');
  check("線形に切り替え: 凡例とURLに反映", [(await page.locator("#legend-max").innerText()).includes("線形"), new URL(page.url()).searchParams.get("scale")], [true, "linear"]);
  await page.selectOption("#x-axis", "th");
  check("同じ軸を両方に選べない(重なると、もう一方が変わる)", await page.inputValue("#y-axis") !== "th", true);
  check("「絞り込みを外して全件で見る」リンクがある", (await page.locator("#scope-chips a").count()) > 0, true);
  await page.close();
}
{
  const { page } = await openMap("?x=ag&y=hi&scale=linear");
  check("年齢区分 × 組織型: 表が出て、不明の件数の注記が出る", [await page.locator("table.heat").count(), (await page.locator("#map-notes").innerText()).includes("不明")], [1, true]);
  await page.close();
}

await browser.close();
server.close();
if (failed) { console.error(`\n${failed} 件の確認が失敗しました`); process.exit(1); }
console.log("\nエビデンスマップと、検索語・発行年・例数の引き継ぎは、すべて期待どおり");
