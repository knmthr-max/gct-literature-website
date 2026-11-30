// エビデンスマップ(2つの軸を選んで、論文の件数をヒートマップにする)の集計と色の計算。画面(evidence-map.js)とテストが使う。
// 画面の絞り込み(assets/app.js)と同じ規則で、現在の絞り込み(URL の kubun / design / f_*)を論文に当てる。
import { FACETS } from "./attr-labels.js";

export const BASIC = "基礎・トランスレーショナル";
// 臨床の研究デザイン(エビデンスの強い順)。基礎・トランスレーショナルは、マップの軸に出さない(属性が無く、強弱の物差しにも乗らないため)
export const DESIGNS = ["SR・MA", "RCT", "非ランダム化試験", "観察研究", "症例報告・集積", "総説", "ガイドライン・コンセンサス", "その他"];
const CLINICAL = DESIGNS;

const facet = (key) => FACETS.find((f) => f.key === key);
const facetCategories = (key, order) => {
  const f = facet(key);
  const keys = order || Object.keys(f.values);
  return keys.map((k) => ({ key: k, label: f.values[k][0] }));
};
const asList = (v) => (v === undefined || v === null || v === "" ? [] : Array.isArray(v) ? v : [v]);

export const YEAR_STEP = 5;
export const yearBin = (year) => (Number.isFinite(year) && year > 0 ? Math.floor(year / YEAR_STEP) * YEAR_STEP : null);
export const yearLabel = (start) => `${start}–${String(start + YEAR_STEP - 1).slice(2)}`;

// 例数(n)の区分。1例(症例報告)が最大の群なので、1 を独立させる
export const N_BINS = [
  { key: "1", label: "1例", max: 1 }, { key: "2-5", label: "2–5", max: 5 }, { key: "6-10", label: "6–10", max: 10 },
  { key: "11-50", label: "11–50", max: 50 }, { key: "51-150", label: "51–150", max: 150 },
  { key: "151-500", label: "151–500", max: 500 }, { key: "501-1000", label: "501–1,000", max: 1000 },
  { key: "1001+", label: "1,001以上", max: Infinity },
];
export const nBin = (n) => (Number.isFinite(n) && n > 0 ? N_BINS.find((b) => n <= b.max).key : null);

// 軸にできる変数。values(paper) はその論文が入る区分のキーの配列(空 = 不明)。categories(papers) は並びと表示名。
// link(params, 区分のキー) は、セルから一覧(index.html)へ飛ぶURLの絞り込みに、その区分の条件を重ねる。
const linkFacet = (params, key, val) => {
  params.set("kubun", "clinical");
  params.set(`f_${key}`, val);
};

export const VARIABLES = [
  { key: "design", label: "研究デザイン", multi: false, link: (params, val) => { params.set("kubun", "clinical"); params.set("design", val); },
    // 基礎・トランスレーショナルの論文は、この軸では集計にも「不明」にも数えない(skip)
    skip: (p) => (p.tags || [])[0] === BASIC,
    values: (p) => asList((p.tags || [])[0]).filter((d) => d !== BASIC), categories: () => DESIGNS.map((d) => ({ key: d, label: d })) },
  { key: "th", label: "臨床テーマ", link: (params, val) => linkFacet(params, "th", val), multi: true,
    values: (p) => asList(p.attrs?.th), categories: () => facetCategories("th") },
  { key: "hi", label: "組織型", link: (params, val) => linkFacet(params, "hi", val), multi: true,
    values: (p) => asList(p.attrs?.hi), categories: () => facetCategories("hi") },
  { key: "si", label: "原発部位", link: (params, val) => linkFacet(params, "si", val), multi: false,
    values: (p) => asList(p.attrs?.si), categories: () => facetCategories("si") },
  { key: "sx", label: "性別", link: (params, val) => linkFacet(params, "sx", val), multi: false,
    values: (p) => asList(p.attrs?.sx), categories: () => facetCategories("sx") },
  { key: "ag", label: "年齢区分", link: (params, val) => linkFacet(params, "ag", val), multi: false,
    values: (p) => asList(p.attrs?.ag), categories: () => facetCategories("ag", ["infant", "child", "adolescent", "adult", "elderly", "mixed"]) },
  { key: "tr", label: "治療", link: (params, val) => linkFacet(params, "tr", val), multi: true,
    values: (p) => asList(p.attrs?.tr), categories: () => facetCategories("tr") },
  { key: "year", label: "発行年(5年刻み)", multi: false,
    link: (params, val) => { params.set("yf", val); params.set("yt", String(Number(val) + YEAR_STEP - 1)); },
    values: (p) => { const b = yearBin(p.year); return b === null ? [] : [String(b)]; },
    categories: (papers) => {
      const bins = [...new Set(papers.map((p) => yearBin(p.year)).filter((b) => b !== null))].sort((a, b) => a - b);
      return bins.map((b) => ({ key: String(b), label: yearLabel(b) }));
    } },
  { key: "n", label: "例数(n)", multi: false,
    link: (params, val) => {
      const i = N_BINS.findIndex((b) => b.key === val);
      params.set("nmin", String(i === 0 ? 1 : N_BINS[i - 1].max + 1));
      if (N_BINS[i].max === Infinity) params.delete("nmax"); else params.set("nmax", String(N_BINS[i].max));
    },
    values: (p) => { const b = nBin(p.attrs?.n); return b === null ? [] : [b]; },
    categories: () => N_BINS.map((b) => ({ key: b.key, label: b.label })) },
];
export const variable = (key) => VARIABLES.find((v) => v.key === key);

// 現在の絞り込み(URL の q / kubun / design / f_* / yf / yt / nmin / nmax)。index.html の syncUrl と同じ形
export function readScope(search) {
  const params = new URLSearchParams(search);
  const kubun = params.get("kubun");
  const int = (key) => (/^\d+$/.test(params.get(key) || "") ? Number(params.get(key)) : null);
  const scope = {
    query: (params.get("q") || "").trim(), kubun: kubun === "clinical" || kubun === "basic" ? kubun : "all",
    designs: new Set(), attr: {}, year: { from: int("yf"), to: int("yt") }, n: { min: int("nmin"), max: int("nmax") },
  };
  if (scope.kubun === "clinical") {
    for (const d of (params.get("design") || "").split(",")) if (CLINICAL.includes(d)) scope.designs.add(d);
    for (const f of FACETS) {
      const values = (params.get(`f_${f.key}`) || "").split(",").filter((v) => f.values[v]);
      if (values.length) scope.attr[f.key] = new Set(values);
    }
  }
  return scope;
}

// 論文が現在の絞り込みに合うか。hitIds は、検索語(q)のヒットした論文IDの Set(検索語が無ければ null)
export function inScope(paper, scope, hitIds = null) {
  const design = (paper.tags || [])[0] || "";
  if (scope.kubun === "clinical" && design === BASIC) return false;
  if (scope.kubun === "basic" && design !== BASIC) return false;
  if (scope.kubun === "clinical" && scope.designs.size && !scope.designs.has(design)) return false;
  for (const [key, sel] of Object.entries(scope.attr)) {
    if (!asList(paper.attrs?.[key]).some((v) => sel.has(v))) return false;
  }
  const { from, to } = scope.year;
  if (from !== null || to !== null) {
    if (!Number.isFinite(paper.year)) return false;
    if (from !== null && paper.year < from) return false;
    if (to !== null && paper.year > to) return false;
  }
  const { min, max } = scope.n;
  if (min !== null || max !== null) {
    const n = paper.attrs?.n;
    if (!Number.isFinite(n)) return false;
    if (min !== null && n < min) return false;
    if (max !== null && n > max) return false;
  }
  return hitIds === null || hitIds.has(paper.id);
}

// 集計。cells.get("x|y") = 件数。論文が複数の値を持つ軸(組織型・臨床テーマ・治療)では、該当するすべてのセルに数える
export function buildMatrix(papers, xKey, yKey) {
  const xv = variable(xKey), yv = variable(yKey);
  const xs = xv.categories(papers), ys = yv.categories(papers);
  const cells = new Map(), xTotals = new Map(), yTotals = new Map();
  let both = 0, unknownX = 0, unknownY = 0;
  for (const p of papers) {
    const a = xv.values(p), b = yv.values(p);
    if (!a.length && !xv.skip?.(p)) unknownX += 1;
    if (!b.length && !yv.skip?.(p)) unknownY += 1;
    if (!a.length || !b.length) continue;
    both += 1;
    for (const x of a) xTotals.set(x, (xTotals.get(x) || 0) + 1);
    for (const y of b) yTotals.set(y, (yTotals.get(y) || 0) + 1);
    for (const x of a) for (const y of b) cells.set(`${x}|${y}`, (cells.get(`${x}|${y}`) || 0) + 1);
  }
  const max = Math.max(0, ...cells.values());
  return { xs, ys, cells, xTotals, yTotals, max, total: papers.length, both, unknownX, unknownY };
}

// 件数 → 0〜1(色の位置)。対数が既定(大きいセルに引っ張られて、小さい差が見えなくなるのを避ける)
export function intensity(count, max, scale = "log") {
  if (!count || !max) return 0;
  return scale === "linear" ? count / max : Math.log(1 + count) / Math.log(1 + max);
}

// 青(少ない)→ 淡緑 → 淡黄 → 橙 → 赤(多い)。青と黄の間に淡緑を挟んで、灰色がかった中間色を避ける
const STOPS = [[0, [219, 234, 254]], [0.22, [125, 176, 250]], [0.38, [167, 227, 212]], [0.55, [253, 230, 138]], [0.76, [251, 146, 60]], [1, [185, 28, 28]]];
export function heatRgb(t) {
  const x = Math.min(1, Math.max(0, t));
  for (let i = 1; i < STOPS.length; i++) {
    if (x <= STOPS[i][0]) {
      const [a, ca] = STOPS[i - 1], [b, cb] = STOPS[i];
      const k = (x - a) / (b - a);
      return ca.map((c, j) => Math.round(c + (cb[j] - c) * k));
    }
  }
  return [...STOPS[STOPS.length - 1][1]];
}
export const heatColor = (t) => `rgb(${heatRgb(t).join(",")})`;
// 背景の明るさから、数字の色(白/濃い灰)を選ぶ
export function textColor(t) {
  const [r, g, b] = heatRgb(t);
  return 0.299 * r + 0.587 * g + 0.114 * b < 150 ? "#fff" : "#1f2933";
}

// セルから一覧(index.html)へ飛ぶURL。現在の絞り込みに、2つの軸の値を重ねる(同じ項目は、セルの値で置き換える)
export function listUrl(baseSearch, xKey, xVal, yKey, yVal) {
  const params = new URLSearchParams(baseSearch);
  for (const [key, val] of [[xKey, xVal], [yKey, yVal]]) variable(key).link(params, val);
  return `index.html?${params.toString()}`;
}
