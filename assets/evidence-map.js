// エビデンスマップの画面。検索データ(search/list.json)を読み、現在の絞り込み(URL)の論文を、選んだ2つの軸で集計して表にする。
import { FACETS } from "./attr-labels.js";
import { VARIABLES, variable, readScope, inScope, buildMatrix, intensity, heatColor, textColor, listUrl } from "./evidence-map-lib.js";

const $ = (id) => document.getElementById(id);
const fmt = (n) => n.toLocaleString("ja-JP");
const url = new URL(location.href);
const DEFAULT_X = "design", DEFAULT_Y = "th";
const state = { x: DEFAULT_X, y: DEFAULT_Y, scale: "log", papers: [], scope: null, scopeSearch: "", hitIds: null, searchNote: false };

// 絞り込み(kubun / design / f_*)だけを取り出す。軸と色の指定(x, y, scale)は含めない
function scopeSearchFrom(search) {
  const params = new URLSearchParams(search);
  for (const key of ["x", "y", "scale"]) params.delete(key);
  return params.toString() ? `?${params.toString()}` : "";
}

function readUrl() {
  const params = new URLSearchParams(location.search);
  if (variable(params.get("x"))) state.x = params.get("x");
  if (variable(params.get("y"))) state.y = params.get("y");
  if (params.get("scale") === "linear") state.scale = "linear";
  state.scopeSearch = scopeSearchFrom(location.search);
  state.scope = readScope(state.scopeSearch);
}

function writeUrl() {
  const params = new URLSearchParams(state.scopeSearch);
  params.set("x", state.x);
  params.set("y", state.y);
  if (state.scale !== "log") params.set("scale", state.scale);
  history.replaceState(null, "", `${location.pathname}?${params.toString()}`);
  $("back-link").href = `index.html${state.scopeSearch}`;
}

// 検索語(q)のヒットした論文のID。文献一覧(assets/app.js)と同じ検索(Pagefind)を使う。1文字の日本語と、Pagefind を読めなかったときは、
// 一覧の核(題名・雑誌・タグ)での部分一致にする(一覧は要約・著者も見るので、まれに差が出る)
async function searchIds(query, papers) {
  const lib = await import("./search-lib.js");
  const allIds = papers.map((p) => p.id);
  const substringIds = async (text) => {
    const needle = text.toLowerCase();
    return new Set(papers.filter((p) => [p.title, p.title_ja, p.journal, ...(p.tags || [])].filter(Boolean).join(" ").toLowerCase().includes(needle)).map((p) => p.id));
  };
  try {
    const [pagefind, idmap] = await Promise.all([
      lib.loadPagefind(new URL("pagefind/pagefind.js", document.baseURI).href),
      fetch(new URL("search/idmap.json", document.baseURI)).then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.json(); }),
    ]);
    const lookup = async (sub) => {
      const found = await lib.searchWord(pagefind, sub);
      if (found === null) return substringIds(sub.text);
      return new Set(found.results.map((r) => idmap[r.id]).filter(Boolean));
    };
    return await lib.evaluateQuery(query, lookup, allIds);
  } catch (error) {
    console.error(error);
    state.searchNote = true;
    return lib.evaluateQuery(query, async (sub) => substringIds(sub.text), allIds);
  }
}

function renderScope(shown) {
  const s = state.scope;
  const chips = [];
  if (s.query) chips.push(`検索語: ${s.query}`);
  if (s.year.from !== null || s.year.to !== null) chips.push(`発行年: ${s.year.from ?? ""}–${s.year.to ?? ""}`);
  if (s.n.min !== null || s.n.max !== null) chips.push(`例数: ${s.n.min ?? ""}–${s.n.max ?? ""}`);
  if (s.kubun !== "all") chips.push(`区分: ${s.kubun === "clinical" ? "臨床" : "基礎"}`);
  if (s.designs.size) chips.push(`研究デザイン: ${[...s.designs].join("・")}`);
  for (const f of FACETS) {
    const sel = s.attr[f.key];
    if (sel && sel.size) chips.push(`${f.ja}: ${[...sel].map((v) => f.values[v][0]).join("・")}`);
  }
  $("scope-text").textContent = `集計の対象: ${fmt(shown)}件` + (chips.length ? "(文献一覧の絞り込みを引き継いでいます)" : "(すべての文献)");
  $("scope-chips").innerHTML = chips.map((c) => `<span class="scope-chip">${c}</span>`).join("")
    + (chips.length ? `<a href="evidence-map.html?x=${state.x}&y=${state.y}">絞り込みを外して全件で見る</a>` : "");
}

function render() {
  writeUrl();
  const papers = state.papers.filter((p) => inScope(p, state.scope, state.hitIds));
  renderScope(papers.length);
  const xv = variable(state.x), yv = variable(state.y);
  const m = buildMatrix(papers, state.x, state.y);
  const head = m.xs.map((c) => `<th scope="col">${c.label}<small>${fmt(m.xTotals.get(c.key) || 0)}</small></th>`).join("");
  const rows = m.ys.map((r) => {
    const tds = m.xs.map((c) => {
      const n = m.cells.get(`${c.key}|${r.key}`) || 0;
      if (!n) return `<td class="zero" title="${r.label} × ${c.label}: 0件">·</td>`;
      const t = intensity(n, m.max, state.scale);
      const style = `background:${heatColor(t)};color:${textColor(t)}`;
      const href = listUrl(state.scopeSearch, state.x, c.key, state.y, r.key);
      const title = `${r.label} × ${c.label}: ${fmt(n)}件`;
      return href
        ? `<td style="${style}" title="${title}(クリックで文献一覧)"><a href="${href}">${fmt(n)}</a></td>`
        : `<td class="nolink" style="${style}" title="${title}">${fmt(n)}</td>`;
    }).join("");
    return `<tr><th scope="row">${r.label}<small>${fmt(m.yTotals.get(r.key) || 0)}</small></th>${tds}</tr>`;
  }).join("");
  $("map-wrap").innerHTML = m.both
    ? `<table class="heat"><thead><tr><th></th>${head}</tr></thead><tbody>${rows}</tbody></table>`
    : `<p class="empty-message">この条件では、2つの軸の値がそろった論文がありません。</p>`;
  $("legend").hidden = !m.both;
  const stops = Array.from({ length: 11 }, (_, i) => heatColor(i / 10)).join(",");
  $("legend-bar").style.background = `linear-gradient(to right, ${stops})`;
  $("legend-max").textContent = `最大 ${fmt(m.max)}件(${state.scale === "log" ? "対数スケール" : "線形スケール"})`;

  const notes = [`縦軸「${yv.label}」・横軸「${xv.label}」の両方の値がある論文: ${fmt(m.both)}件(対象 ${fmt(papers.length)}件のうち)。`];
  if (m.unknownY || m.unknownX) notes.push(`不明(抄録に書かれていない・属性なし)で集計に入らない論文: ${xv.label}が不明 ${fmt(m.unknownX)}件、${yv.label}が不明 ${fmt(m.unknownY)}件(重なりあり)。`);
  if (xv.multi || yv.multi) notes.push(`${[xv, yv].filter((v) => v.multi).map((v) => `「${v.label}」`).join("と")}は、1つの論文が複数の値を持つため、該当するすべてのセルに数えています。セルの合計は論文数より多くなります。`);
  if ([xv, yv].some((v) => v.key !== "design" && v.key !== "year")) notes.push("属性(臨床テーマ・組織型・部位など)は、臨床の論文にだけ付けています。基礎・トランスレーショナルの論文は、属性の軸では集計に入りません。");
  if (state.searchNote) notes.push("検索語の検索データを読み込めなかったため、題名・雑誌・タグの範囲で検索しています。");
  $("map-notes").innerHTML = notes.map((n) => `<li>${n}</li>`).join("");
}

function fillSelects() {
  const options = VARIABLES.map((v) => `<option value="${v.key}">${v.label}</option>`).join("");
  for (const id of ["x-axis", "y-axis"]) $(id).innerHTML = options;
  syncSelects();
}
function syncSelects() { $("x-axis").value = state.x; $("y-axis").value = state.y; }

function bind() {
  $("x-axis").addEventListener("change", (e) => { state.x = e.target.value; if (state.y === state.x) state.y = VARIABLES.find((v) => v.key !== state.x).key; syncSelects(); render(); });
  $("y-axis").addEventListener("change", (e) => { state.y = e.target.value; if (state.x === state.y) state.x = VARIABLES.find((v) => v.key !== state.y).key; syncSelects(); render(); });
  $("swap").addEventListener("click", () => { [state.x, state.y] = [state.y, state.x]; syncSelects(); render(); });
  for (const r of document.querySelectorAll('input[name="scale"]')) {
    r.addEventListener("change", () => { state.scale = r.value; render(); });
  }
}

async function init() {
  readUrl();
  fillSelects();
  for (const r of document.querySelectorAll('input[name="scale"]')) r.checked = r.value === state.scale;
  bind();
  try {
    const res = await fetch(new URL("search/list.json", document.baseURI));
    if (!res.ok) throw new Error(String(res.status));
    state.papers = await res.json();
  } catch (error) {
    $("error-message").hidden = false;
    $("scope-text").textContent = "データを読み込めませんでした。";
    return;
  }
  if (state.scope.query) {
    $("scope-text").textContent = "検索語で絞り込み中…";
    state.hitIds = await searchIds(state.scope.query, state.papers);
  }
  render();
}
init();
