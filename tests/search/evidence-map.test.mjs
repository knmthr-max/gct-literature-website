import test from "node:test";
import assert from "node:assert/strict";
import { buildMatrix, inScope, readScope, listUrl, intensity, heatColor, textColor, nBin, yearBin, yearLabel, variable, VARIABLES } from "../../assets/evidence-map-lib.js";

const P = (id, tags, attrs = {}, year = 2020) => ({ id, tags, attrs, year });
const papers = [
  P("a", ["RCT"], { th: ["surgery", "chemotherapy"], ag: "adult", n: 40 }, 2018),
  P("b", ["RCT"], { th: ["surgery"], ag: "child", n: 1200 }, 2021),
  P("c", ["観察研究"], { th: ["surgery"] }, 2021),
  P("d", ["基礎・トランスレーショナル"], {}, 2019),
  P("e", ["症例報告・集積"], { th: ["chemotherapy"], ag: "adult", n: 1 }, 2025),
];

test("buildMatrix: 複数の値を持つ軸は、該当するすべてのセルに数える", () => {
  const m = buildMatrix(papers, "design", "th");
  assert.equal(m.cells.get("RCT|surgery"), 2);
  assert.equal(m.cells.get("RCT|chemotherapy"), 1);
  assert.equal(m.cells.get("観察研究|surgery"), 1);
  assert.equal(m.cells.get("症例報告・集積|chemotherapy"), 1);
  assert.equal(m.both, 4); // 論文は4件(基礎は軸の外)。セルの合計(5)より少ない
  assert.equal(m.max, 2);
});

test("buildMatrix: 基礎研究は、研究デザインの軸でも「不明」にも数えない。属性が無い臨床論文は不明に数える", () => {
  const m = buildMatrix(papers, "design", "ag");
  assert.equal(m.unknownX, 0); // 基礎(d)は skip
  assert.equal(m.unknownY, 2); // 年齢区分が不明: c(属性なし)と d(基礎。属性の軸では skip しないので数える)
  assert.deepEqual(m.xs.map((c) => c.key).includes("基礎・トランスレーショナル"), false);
});

test("発行年(5年刻み)と例数の区分", () => {
  assert.equal(yearBin(2024), 2020);
  assert.equal(yearBin(2025), 2025);
  assert.equal(yearLabel(2020), "2020–24");
  assert.deepEqual([1, 2, 5, 6, 10, 11, 50, 51, 150, 151, 500, 501, 1000, 1001, 2159883].map(nBin),
    ["1", "2-5", "2-5", "6-10", "6-10", "11-50", "11-50", "51-150", "51-150", "151-500", "151-500", "501-1000", "501-1000", "1001+", "1001+"]);
  assert.equal(nBin(0), null);
  assert.equal(nBin(undefined), null);
});

test("readScope / inScope: 区分・研究デザイン・属性・発行年・例数・検索語の絞り込みを一覧と同じ規則で当てる", () => {
  const s = readScope("?kubun=clinical&design=RCT,観察研究&f_th=surgery&yf=2019&yt=2021&nmin=10");
  assert.equal(s.kubun, "clinical");
  assert.deepEqual([...s.designs], ["RCT", "観察研究"]);
  const ids = papers.filter((p) => inScope(p, s)).map((p) => p.id);
  assert.deepEqual(ids, ["b"]); // a は 2018 年、c は例数なし、b だけが残る
  assert.equal(inScope(papers[0], readScope("")), true);
  assert.equal(inScope(papers[3], readScope("?kubun=clinical")), false);
  assert.equal(inScope(papers[3], readScope("?kubun=basic")), true);
  assert.equal(inScope(papers[0], readScope(""), new Set(["x"])), false); // 検索語にヒットしない
  assert.equal(inScope(papers[0], readScope(""), new Set(["a"])), true);
  assert.equal(readScope("?yf=abc").year.from, null);
});

test("listUrl: 現在の絞り込みに、セルの2つの条件を重ねる(検索語などは残す)", () => {
  assert.equal(listUrl("?q=seminoma&kubun=clinical&f_hi=mature_teratoma", "year", "2020", "n", "51-150"),
    "index.html?q=seminoma&kubun=clinical&f_hi=mature_teratoma&yf=2020&yt=2024&nmin=51&nmax=150");
  assert.equal(listUrl("", "design", "RCT", "n", "1001+"), "index.html?kubun=clinical&design=RCT&nmin=1001");
  assert.equal(listUrl("?f_si=testis", "th", "surgery", "n", "1"), "index.html?f_si=testis&kubun=clinical&f_th=surgery&nmin=1&nmax=1");
  assert.equal(listUrl("?yf=2000&yt=2004", "year", "2020", "th", "surgery"), "index.html?yf=2020&yt=2024&kubun=clinical&f_th=surgery"); // 同じ項目はセルの値で置き換える
  for (const a of VARIABLES) for (const b of VARIABLES) if (a.key !== b.key) assert.ok(listUrl("", a.key, a.categories(papers)[0]?.key ?? "x", b.key, b.categories(papers)[0]?.key ?? "x").startsWith("index.html?"));
});

test("色: 対数が既定で、大きいセルに引っ張られない。0 は色なし。数字の色は背景の明るさで決まる", () => {
  assert.equal(intensity(0, 100), 0);
  assert.ok(intensity(10, 1000, "log") > intensity(10, 1000, "linear") * 5);
  assert.equal(intensity(1000, 1000), 1);
  assert.equal(heatColor(0), "rgb(219,234,254)");
  assert.equal(heatColor(1), "rgb(185,28,28)");
  assert.equal(textColor(1), "#fff");
  assert.equal(textColor(0), "#1f2933");
  assert.ok(variable("year") && variable("n") && variable("ag"));
});
