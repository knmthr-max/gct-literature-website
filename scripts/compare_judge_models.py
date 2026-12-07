#!/usr/bin/env python3
"""別のモデルで、関連性の判定(process_batch.py と同じプロンプト)を再現し、DB にある判定(Haiku 5.5)との一致率を出す。

DB は変更しない。結果は別の JSONL に出す(再開できる)。
  run     指定した論文(PMID を1行ずつ書いたファイル)を、指定モデルで判定する
  report  結果を、DB の判定と比べる(関連性の4分類、公開の可否の3分類、研究デザイン、食い違い一覧)

    python3 scripts/compare_judge_models.py run --db-dir <data>/master --pmids sample.txt --out out.jsonl \
        --model claude-haiku-4-5 --effort low
    python3 scripts/compare_judge_models.py report --db-dir <data>/master --results out.jsonl [--tsv diffs.tsv]
"""
import argparse
import collections
import json
import os
import pathlib
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import process_batch as pb  # noqa: E402
from gct_db import existing_shard_paths  # noqa: E402

STATUS = {"relevant": "掲載", "uncertain": "要確認", "not_relevant": "除外", "cns_gct": "除外"}


def load_rows(db_dir, pmids):
    rows = {}
    for path in existing_shard_paths(db_dir):
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        for pmid in pmids:
            row = conn.execute("SELECT * FROM papers WHERE pmid = ?", (pmid,)).fetchone()
            if row:
                rows[pmid] = row
        conn.close()
    return rows


def run(args):
    # 別のモデルとの比較が目的なので、ここだけは別のモデルを許可する。結果は DB に入れない(別の JSONL に出すだけ)
    os.environ[pb.ALLOW_OTHER_MODEL_ENV] = "1"
    pmids = [p.strip() for p in args.pmids.read_text().split() if p.strip()]
    rows = load_rows(args.db_dir, pmids)
    done = set()
    if args.out.is_file():
        done = {json.loads(line)["pmid"] for line in args.out.read_text(encoding="utf-8").splitlines() if line.strip()}
    todo = [rows[p] for p in pmids if p in rows and p not in done]
    glossary = pb.load_glossary(pb.default_glossary_path(args.db_dir))
    print(f"{len(done)} already done, {len(todo)} to do, model={args.model} effort={args.effort or '(none)'}")
    total = 0.0
    for i in range(0, len(todo), args.batch_size):
        batch = todo[i:i + args.batch_size]
        result, cost = pb.call_claude(pb.claude_prompt(batch, glossary), model=args.model, effort=args.effort,
                                      max_retries=args.retries)
        total += cost
        with args.out.open("a", encoding="utf-8") as f:
            for row in batch:
                item = result.get(row["pmid"])
                if item:
                    f.write(json.dumps({"pmid": row["pmid"], "model": args.model, "effort": args.effort,
                                        "relevance": item.get("relevance"), "reason": item.get("relevance_reason"),
                                        "study_design": item.get("study_design"),
                                        "title_ja": item.get("title_ja"), "abstract_ja": item.get("abstract_ja")},
                                       ensure_ascii=False) + "\n")
        print(f"batch {i // args.batch_size + 1}: {len(result)}/{len(batch)} results, ${cost:.4f}")
        if cost > args.max_batch_cost:
            raise SystemExit(f"stopped: a batch cost ${cost:.4f} (> ${args.max_batch_cost})")
    print(json.dumps({"cost": round(total, 4)}))


def report(args):
    results = [json.loads(line) for line in args.results.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = load_rows(args.db_dir, [r["pmid"] for r in results])
    pairs = []
    for r in results:
        row = rows.get(r["pmid"])
        ref = (row["ai_relevance"] or "") if row else ""
        if ref in STATUS and r["relevance"] in STATUS:
            tags = json.loads(row["ai_tags"] or "[]")
            pairs.append((r, ref, tags[0] if tags else ""))
    n = len(pairs)
    print(f"比較できた件数: {n} / {len(results)}(判定が空の論文は除く)")
    same4 = sum(1 for r, ref, _ in pairs if r["relevance"] == ref)
    same3 = sum(1 for r, ref, _ in pairs if STATUS[r["relevance"]] == STATUS[ref])
    print(f"関連性(4分類)の一致: {same4}/{n} = {same4 / n:.1%}")
    print(f"公開の可否(掲載/要確認/除外)の一致: {same3}/{n} = {same3 / n:.1%}")
    print("\n混同行列(行=Haiku 5.5、列=比較したモデル):")
    labels = ["relevant", "uncertain", "not_relevant", "cns_gct"]
    counts = collections.Counter((ref, r["relevance"]) for r, ref, _ in pairs)
    print("%-14s" % "" + "".join("%14s" % c for c in labels))
    for a in labels:
        print("%-14s" % a + "".join("%14d" % counts[(a, b)] for b in labels))
    designs = [(r["study_design"], t) for r, _, t in pairs if t]
    if designs:
        sd = sum(1 for a, b in designs if a == b)
        print(f"\n研究デザイン(本番の最終タグとの比較。再分類で変わったものを含む参考値): {sd}/{len(designs)} = {sd / len(designs):.1%}")
    diffs = [(r, ref) for r, ref, _ in pairs if r["relevance"] != ref]
    if args.tsv:
        with args.tsv.open("w", encoding="utf-8") as f:
            f.write("pmid\tHaiku5.5\t比較モデル\t題名\t比較モデルの理由\n")
            for r, ref in diffs:
                f.write("\t".join([r["pmid"], ref, r["relevance"], (rows[r["pmid"]]["title"] or "")[:100].replace("\t", " "),
                                   (r["reason"] or "").replace("\t", " ").replace("\n", " ")]) + "\n")
        print(f"\n食い違い {len(diffs)} 件を {args.tsv} に出力")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--db-dir", type=pathlib.Path, required=True)
    p.add_argument("--pmids", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--effort", default="low")
    p.add_argument("--batch-size", type=int, default=25)
    p.add_argument("--retries", type=int, default=1)
    p.add_argument("--max-batch-cost", type=float, default=0.05)
    p.set_defaults(func=run)
    p = sub.add_parser("report")
    p.add_argument("--db-dir", type=pathlib.Path, required=True)
    p.add_argument("--results", type=pathlib.Path, required=True)
    p.add_argument("--tsv", type=pathlib.Path)
    p.set_defaults(func=report)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
