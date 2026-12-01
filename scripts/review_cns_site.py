#!/usr/bin/env python3
"""新規に取り込んだ文献のうち、抽出した「原発部位」が中枢神経のものを、公開の前に一覧にして、人が確認する。

背景: 原発部位が中枢神経の論文が、掲載のまま公開されていた(2026-11 に、人が一覧で確認して 62 件を除外)。
AI の関連性の判定(CNS-GCT かどうか)を通っても、属性の「原発部位」が中枢神経なら、人の目で確認してから公開する。

  list   公開前(未公開・対象外でない)で、原発部位が中枢神経の論文を、確認用の TSV に出す。--hold を付けると、確認が終わるまで公開から外す
         (human_review_status = 'cns_review'。bulk_publish_decisions.py と、公開前レビューの書き出しは、これが空の論文だけを対象にするので、自動で外れる)
  apply  TSV の「人の判断」列(掲載 / 除外)を反映する。除外 → 対象外(データは残る)。掲載 → 公開の対象に戻す(確認済みの印を残す)。
         空欄の行は、そのまま保留。元の状態は --backup に JSONL で保存する。

    python3 scripts/review_cns_site.py list  --db-dir <data>/master --attributes <data>/processed/attributes_v2 \\
        --case <data>/processed/case_attributes/full.jsonl [... 後ろが前を上書き] --out <data>/processed/relevance_review/cns_site_review_<日付>.tsv [--hold]
    python3 scripts/review_cns_site.py apply --db-dir <data>/master --decisions <上のTSV> \\
        --backup <data>/processed/relevance_review/status_backup_<日付>_cns_site.jsonl [--apply]
"""
import argparse
import csv
import datetime
import json
import pathlib
import sqlite3
import sys

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import sync_site_attributes as ssa  # noqa: E402
from gct_db import existing_shard_paths  # noqa: E402

HOLD = "cns_review"
CHECKED = "原発部位=中枢神経の確認済み"
COLUMNS = ["pmid", "年", "研究デザイン", "AIの関連性", "状態", "原題", "題名(和訳)", "要約(和訳)", "AIの理由", "人の判断(掲載/除外)"]
DECISIONS = {"掲載": "keep", "除外": "exclude"}


def cns_pmids(attributes_dir, case_paths):
    """抽出結果(sync_site_attributes と同じ重ね方)で、原発部位が中枢神経の PMID"""
    rows = ssa.build(attributes_dir, case_paths)
    return {pmid for pmid, info in rows.items() if (info.get("core") or {}).get("si") == "cns"}


def candidates(conn, pmids):
    """公開前で、対象外でなく、まだ確認していない(保留中も含む)論文"""
    out = []
    for row in conn.execute(
            "SELECT pmid, publication_year, ai_tags, ai_relevance, relevance_status, title, ai_title_ja, ai_summary_ja, "
            "ai_relevance_reason, relevance_note, human_review_status FROM papers "
            "WHERE relevance_status IN ('kept', 'needs_review') AND COALESCE(published_to_site, 0) = 0 "
            "AND (human_review_status IS NULL OR human_review_status = ?)", (HOLD,)):
        if row[0] in pmids and CHECKED not in (row[9] or ""):
            out.append(row)
    return out


def cmd_list(args):
    pmids = cns_pmids(args.attributes, args.case)
    found = []
    for path in existing_shard_paths(args.db_dir):
        conn = sqlite3.connect(path)
        for row in candidates(conn, pmids):
            found.append((path, row))
        conn.close()
    found.sort(key=lambda item: (-(item[1][1] or 0), item[1][0]))
    print(f"原発部位が中枢神経で、公開前の論文: {len(found)} 件")
    if args.out and found:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter="\t")
            writer.writerow(COLUMNS)
            for _, r in found:
                tags = json.loads(r[2] or "[]")
                writer.writerow([r[0], r[1], tags[0] if tags else "", r[3] or "", r[4], r[5] or "", r[6] or "",
                                 (r[7] or "").replace("\n", " "), (r[8] or "").replace("\n", " "), ""])
        print(f"確認用の一覧: {args.out}(「人の判断」列に 掲載 / 除外 を書く)")
    if args.hold and found:
        for path in {p for p, _ in found}:
            conn = sqlite3.connect(path)
            conn.executemany("UPDATE papers SET human_review_status = ? WHERE pmid = ? AND human_review_status IS NULL",
                             [(HOLD, r[0]) for p, r in found if p == path])
            conn.commit()
            conn.close()
        print(f"{len(found)} 件を、確認が終わるまで公開から外しました(human_review_status = '{HOLD}')")
    elif found and not args.hold:
        print("(--hold なし: 公開からは外していません)")


def read_decisions(path):
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        return {(r.get("pmid") or "").strip(): DECISIONS.get((r.get("人の判断(掲載/除外)") or "").strip())
                for r in reader if (r.get("pmid") or "").strip()}


def cmd_apply(args):
    decisions = read_decisions(args.decisions)
    today = datetime.date.today().isoformat()
    todo, skipped, pending = [], [], 0
    shards = {}
    for path in existing_shard_paths(args.db_dir):
        conn = sqlite3.connect(path)
        for pmid, decision in decisions.items():
            row = conn.execute("SELECT relevance_status, relevance_note, human_review_status, published_to_site FROM papers WHERE pmid = ?",
                               (pmid,)).fetchone()
            if row is None:
                continue
            shards[pmid] = path
            if decision is None:
                pending += 1
            elif row[2] != HOLD:
                skipped.append(pmid)   # 保留中(cns_review)でない論文は触らない
            else:
                todo.append((pmid, decision, row))
        conn.close()
    n_ex = sum(1 for _, d, _ in todo if d == "exclude")
    print(f"反映する: 除外 {n_ex} 件 / 掲載 {len(todo) - n_ex} 件 | 判断が空(保留のまま) {pending} 件 | 保留中でないため触らない {len(skipped)} 件")
    if skipped:
        print("  触らない PMID:", ", ".join(skipped))
    if not args.apply:
        print("(dry run: nothing written; pass --apply)")
        return
    if args.backup:
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        with args.backup.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps({"pmid": p, "old_status": r[0], "old_note": r[1], "old_human_review_status": r[2], "decision": d},
                                    ensure_ascii=False) + "\n" for p, d, r in todo)
    for pmid, decision, row in todo:
        conn = sqlite3.connect(shards[pmid])
        if decision == "exclude":
            note = f"人の判断({today}): 原発部位が中枢神経のため除外(公開前の確認)。データは残る。"
            conn.execute("UPDATE papers SET relevance_status = 'excluded', relevance_note = ?, human_review_status = NULL, "
                         "relevance_reviewed_at = datetime('now') WHERE pmid = ?", (note, pmid))
        else:
            note = f"人の判断({today}): {CHECKED}、掲載。" + (f" {row[1]}" if row[1] else "")
            conn.execute("UPDATE papers SET human_review_status = NULL, relevance_note = ?, relevance_reviewed_at = datetime('now') "
                         "WHERE pmid = ?", (note, pmid))
        conn.commit()
        conn.close()
    print("applied")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list")
    p.add_argument("--db-dir", type=pathlib.Path, required=True)
    p.add_argument("--attributes", type=pathlib.Path, required=True)
    p.add_argument("--case", type=pathlib.Path, nargs="+", required=True, help="症例報告の抽出結果(後ろが前を上書き)")
    p.add_argument("--out", type=pathlib.Path)
    p.add_argument("--hold", action="store_true", help="確認が終わるまで公開から外す")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("apply")
    p.add_argument("--db-dir", type=pathlib.Path, required=True)
    p.add_argument("--decisions", type=pathlib.Path, required=True)
    p.add_argument("--backup", type=pathlib.Path)
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_apply)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
