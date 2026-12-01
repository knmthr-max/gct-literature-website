#!/usr/bin/env python3
"""公開文献のうち、オープンアクセス(OA)の全文を機械的に取得できるものを調べる(全文はまだ取得しない)。

将来のRAG構築に向けた全文収集の第一段階。OAで取れる論文を先に分け、残りだけを慶應の購読契約
(EndNote 21 の Find Full Text 等)で取りに行く。購読経由の取得件数を減らし、出版社による大量
ダウンロードの遮断を避けるため(手順書: GCT_fulltext_collection_plan_v1.md の §3-2 手順1)。

    fetch    Europe PMC の検索API(1回に100件の PMID)で、PMCID・OAサブセットか・ライセンス・全文リンクを取得し、
             JSONL に追記する(再開可能。取得済みの PMID は飛ばす)。抄録などの本文は保存しない
    summary  取得結果を、研究デザイン別・年代別に集計して表示する。--targets-out を付けると、OA全文が
             無い論文を優先順(研究デザイン→新しい順)に並べた TSV を書く(EndNote 用の対象リストの元)

    python3 scripts/check_oa_fulltext.py fetch   --papers data/papers --out <data>/processed/fulltext/oa_status.jsonl
    python3 scripts/check_oa_fulltext.py summary --papers data/papers --out <data>/processed/fulltext/oa_status.jsonl \\
        [--targets-out <data>/processed/fulltext/endnote_targets.tsv]

分類(1論文に1つ):
  oa_subset       Europe PMC/PMC の OAサブセット(ライセンス明示。公式APIで全文XMLを機械取得できる)
  free_not_oa     PMC/Europe PMC で無料で読めるが OAサブセット外(読めるが、一括取得の対象にしない)
  free_elsewhere  出版社サイト等に無料の全文リンクがある(取得は各サイトの規約に従う。個別に判断)
  no_free         無料の全文が見つからない(購読契約での取得対象)
  not_found       Europe PMC に PMID が無い
"""
import argparse
import collections
import json
import pathlib
import sys
import time
import urllib.parse
import urllib.request

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import papers_store  # noqa: E402

API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
USER_AGENT = "gct-literature-website/check_oa_fulltext (non-commercial academic research)"
BATCH = 100
PAUSE = 0.5  # 秒。Europe PMC への負荷を抑える

CATEGORIES = ("oa_subset", "free_not_oa", "free_elsewhere", "no_free", "not_found")
# RAGで根拠として使う価値が高い順(手順書 §4 Phase 2)
DESIGN_PRIORITY = ["SR・MA", "RCT", "非ランダム化試験", "ガイドライン・コンセンサス", "観察研究", "総説",
                   "症例報告・集積", "基礎・トランスレーショナル", "その他", ""]
FREE_CODES = {"OA", "F"}  # Europe PMC の availabilityCode: OA=open access, F=free(S=購読)


def compact(result):
    """Europe PMC の1件から、判定に必要な項目だけを残す(抄録・題名は保存しない)。"""
    links = (result.get("fullTextUrlList") or {}).get("fullTextUrl") or []
    return {
        "pmid": str(result.get("pmid") or result.get("id") or ""),
        "pmcid": result.get("pmcid") or "",
        "doi": result.get("doi") or "",
        "is_open_access": result.get("isOpenAccess") == "Y",
        "in_pmc": result.get("inPMC") == "Y",
        "in_epmc": result.get("inEPMC") == "Y",
        "license": result.get("license") or "",
        "links": [{"code": l.get("availabilityCode") or "", "site": l.get("site") or "",
                   "style": l.get("documentStyle") or "", "url": l.get("url") or ""} for l in links],
    }


def classify(rec):
    if rec is None or rec.get("not_found"):
        return "not_found"
    if rec.get("is_open_access"):
        return "oa_subset"
    if rec.get("in_pmc") or rec.get("in_epmc"):
        return "free_not_oa"
    if any(l.get("code") in FREE_CODES for l in rec.get("links", [])):
        return "free_elsewhere"
    return "no_free"


def query_for(pmids):
    return "(" + " OR ".join(f"EXT_ID:{p}" for p in pmids) + ") AND SRC:MED"


def search(pmids, retries=4):
    params = urllib.parse.urlencode({"query": query_for(pmids), "resultType": "core", "format": "json",
                                     "pageSize": 1000})
    req = urllib.request.Request(f"{API}?{params}", headers={"User-Agent": USER_AGENT})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except Exception as exc:  # 通信エラーは待って再試行
            if attempt == retries:
                raise
            wait = 2 ** (attempt + 1)
            print(f"  retry in {wait}s ({exc})", file=sys.stderr)
            time.sleep(wait)


def visible_papers(papers):
    return [p for p in papers if p.get("pmid") and p.get("relevance_status") != "excluded"]


def load_status(path):
    status = {}
    path = pathlib.Path(path)
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                status[rec["pmid"]] = rec
    return status


def cmd_fetch(args):
    papers = visible_papers(papers_store.load(args.papers))
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = load_status(out)
    todo = [str(p["pmid"]) for p in papers if str(p["pmid"]) not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"対象 {len(papers)} 件、取得済み {len(done)} 件、今回 {len(todo)} 件")
    fetched_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with out.open("a", encoding="utf-8") as fh:
        for i in range(0, len(todo), BATCH):
            batch = todo[i:i + BATCH]
            data = search(batch)
            found = {}
            for result in (data.get("resultList") or {}).get("result") or []:
                rec = compact(result)
                if rec["pmid"] in batch:
                    found[rec["pmid"]] = rec
            for pmid in batch:
                rec = found.get(pmid) or {"pmid": pmid, "not_found": True}
                rec["fetched_at"] = fetched_at
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"  {min(i + BATCH, len(todo))}/{len(todo)}")
            time.sleep(PAUSE)


def design_of(paper):
    tags = paper.get("tags") or []
    return tags[0] if tags else ""


def decade_of(paper):
    return papers_store.shard_name(paper.get("year"))


def summarize(papers, status):
    """研究デザイン別・年代別の (行ラベル → Counter(分類)) を返す。"""
    by_design = collections.defaultdict(collections.Counter)
    by_decade = collections.defaultdict(collections.Counter)
    for p in papers:
        cat = classify(status.get(str(p["pmid"])))
        by_design[design_of(p)][cat] += 1
        by_decade[decade_of(p)][cat] += 1
    return by_design, by_decade


def print_table(title, rows, order):
    print(f"\n## {title}\n")
    print("| 区分 | 件数 | " + " | ".join(CATEGORIES) + " | OA全文あり(%) |")
    print("|---|---:|" + "---:|" * len(CATEGORIES) + "---:|")
    total = collections.Counter()
    for key in order:
        if key not in rows:
            continue
        c = rows[key]
        total.update(c)
        n = sum(c.values())
        print(f"| {key or '(タグなし)'} | {n} | " + " | ".join(str(c[k]) for k in CATEGORIES)
              + f" | {c['oa_subset'] / n * 100:.1f} |")
    n = sum(total.values())
    if n:
        print(f"| 合計 | {n} | " + " | ".join(str(total[k]) for k in CATEGORIES)
              + f" | {total['oa_subset'] / n * 100:.1f} |")


def priority_key(paper):
    design = design_of(paper)
    rank = DESIGN_PRIORITY.index(design) if design in DESIGN_PRIORITY else len(DESIGN_PRIORITY)
    try:
        year = int(paper.get("year"))
    except (TypeError, ValueError):
        year = 0
    return (rank, -year, str(paper["pmid"]))


def cmd_summary(args):
    papers = visible_papers(papers_store.load(args.papers))
    status = load_status(args.out)
    missing = sum(1 for p in papers if str(p["pmid"]) not in status)
    if missing:
        print(f"注意: 未取得 {missing} 件は not_found として数えている(fetch を再実行すること)")
    by_design, by_decade = summarize(papers, status)
    print_table("研究デザイン別", by_design, DESIGN_PRIORITY)
    print_table("年代別", by_decade, papers_store.SHARD_ORDER)
    if args.targets_out:
        targets = sorted((p for p in papers if classify(status.get(str(p["pmid"]))) != "oa_subset"), key=priority_key)
        out = pathlib.Path(args.targets_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            fh.write("rank\tpmid\tdoi\tyear\tdesign\tcategory\tjournal\n")
            for rank, p in enumerate(targets, 1):
                rec = status.get(str(p["pmid"])) or {}
                fh.write("\t".join([str(rank), str(p["pmid"]), p.get("doi") or rec.get("doi") or "",
                                    str(p.get("year") or ""), design_of(p),
                                    classify(status.get(str(p["pmid"]))), p.get("journal") or ""]) + "\n")
        print(f"\nOA全文の無い {len(targets)} 件を {out} に書いた")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--papers", required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--limit", type=int, default=0, help="今回取得する最大件数(試験用)")
    f.set_defaults(func=cmd_fetch)
    s = sub.add_parser("summary")
    s.add_argument("--papers", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--targets-out")
    s.set_defaults(func=cmd_summary)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
