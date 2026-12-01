import csv
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from gct_db import connect, shard_path  # noqa: E402

SCRIPT = str(ROOT / "scripts" / "review_cns_site.py")


def run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)


class ReviewCnsSite(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.db = self.tmp / "master"
        conn = connect(shard_path(self.db, "2020s"))
        rows = [  # pmid, status, published, hrs
            ("1", "kept", 0, None), ("2", "needs_review", 0, None), ("3", "kept", 1, "approved"),
            ("4", "excluded", 0, None), ("5", "kept", 0, None), ("6", "kept", 0, None),
        ]
        for pmid, status, pub, hrs in rows:
            conn.execute(
                "INSERT INTO papers (pmid, publication_year, title, ai_tags, ai_relevance, relevance_status, published_to_site, "
                "human_review_status, ai_title_ja, ai_summary_ja, ai_abstract_ja, ai_summary_en, ingested_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'x')",
                (pmid, 2025, f"Title {pmid}", '["症例報告・集積"]', "relevant", status, pub, hrs, f"題名{pmid}", "要約", "抄録", "summary"))
        conn.commit()
        conn.close()
        self.attr = self.tmp / "attributes_v2"
        self.attr.mkdir()
        self.case = self.tmp / "case.jsonl"
        # 1,2,3,4 は中枢神経。5 は精巣。6 は抽出なし。1 は、後のファイルで上書きされて精巣になる → 一覧に出ない
        self.case.write_text("\n".join(json.dumps({"pmid": p, "primary_site": s, "sex": "male", "age_group": "adult"})
                                       for p, s in [("1", "cns"), ("2", "cns"), ("3", "cns"), ("4", "cns"), ("5", "testis")]) + "\n")
        self.redo = self.tmp / "redo.jsonl"
        self.redo.write_text(json.dumps({"pmid": "1", "primary_site": "testis", "sex": "male", "age_group": "adult"}) + "\n")
        self.out = self.tmp / "review.tsv"

    def status(self, pmid):
        conn = connect(shard_path(self.db, "2020s"))
        row = conn.execute("SELECT relevance_status, human_review_status, relevance_note FROM papers WHERE pmid = ?", (pmid,)).fetchone()
        conn.close()
        return tuple(row)

    def list_cmd(self, *extra, case=None):
        return run("list", "--db-dir", str(self.db), "--attributes", str(self.attr),
                   "--case", *(case or [str(self.case)]), "--out", str(self.out), *extra)

    def test_list_picks_unpublished_live_cns_papers_only(self):
        result = self.list_cmd()
        self.assertEqual(result.returncode, 0, result.stderr)
        pmids = [r["pmid"] for r in csv.DictReader(self.out.open(encoding="utf-8"), delimiter="\t")]
        self.assertEqual(sorted(pmids), ["1", "2"])  # 3 は公開済み、4 は対象外、5 は精巣、6 は抽出なし
        self.assertEqual(self.status("1")[1], None)  # --hold なしでは、公開から外さない

    def test_later_case_file_overrides_the_site(self):
        self.list_cmd(case=[str(self.case), str(self.redo)])
        pmids = [r["pmid"] for r in csv.DictReader(self.out.open(encoding="utf-8"), delimiter="\t")]
        self.assertEqual(pmids, ["2"])

    def test_hold_removes_from_bulk_publish_candidates(self):
        self.list_cmd("--hold")
        self.assertEqual(self.status("1")[1], "cns_review")
        decisions = self.tmp / "d.tsv"
        r = subprocess.run([sys.executable, str(ROOT / "scripts/bulk_publish_decisions.py"), "--db-dir", str(self.db),
                            "--year-from", "1900", "--year-to", "2100", "--out", str(decisions)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x["pmid"] for x in csv.DictReader(decisions.open(encoding="utf-8"), delimiter="\t")], ["5", "6"])

    def test_apply_excludes_releases_and_keeps_undecided_on_hold(self):
        self.list_cmd("--hold")
        rows = list(csv.reader(self.out.open(encoding="utf-8"), delimiter="\t"))
        head, body = rows[0], rows[1:]
        col = head.index("人の判断(掲載/除外)")
        for row in body:
            row[col] = {"1": "除外", "2": ""}.get(row[0], "")
        # 5 は保留中でないのに、除外と書かれた(触ってはいけない)
        body.append(["5"] + [""] * (len(head) - 1))
        body[-1][col] = "除外"
        with self.out.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter="\t")
            w.writerow(head)
            w.writerows(body)
        backup = self.tmp / "bk.jsonl"
        dry = run("apply", "--db-dir", str(self.db), "--decisions", str(self.out), "--backup", str(backup))
        self.assertIn("dry run", dry.stdout)
        self.assertEqual(self.status("1")[0], "kept")  # ドライランでは書かない
        res = run("apply", "--db-dir", str(self.db), "--decisions", str(self.out), "--backup", str(backup), "--apply")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.status("1")[:2], ("excluded", None))
        self.assertIn("中枢神経のため除外", self.status("1")[2])
        self.assertEqual(self.status("2")[:2], ("needs_review", "cns_review"))  # 空欄は保留のまま
        self.assertEqual(self.status("5")[:2], ("kept", None))  # 保留中でない論文は触らない
        self.assertEqual(json.loads(backup.read_text().splitlines()[0])["old_status"], "kept")

    def test_apply_keep_releases_the_hold_and_marks_checked(self):
        self.list_cmd("--hold")
        rows = list(csv.reader(self.out.open(encoding="utf-8"), delimiter="\t"))
        col = rows[0].index("人の判断(掲載/除外)")
        for row in rows[1:]:
            row[col] = "掲載"
        with self.out.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f, delimiter="\t").writerows(rows)
        run("apply", "--db-dir", str(self.db), "--decisions", str(self.out), "--apply")
        status = self.status("1")
        self.assertEqual(status[:2], ("kept", None))
        self.assertIn("原発部位=中枢神経の確認済み", status[2])
        again = self.list_cmd()  # 確認済みは、もう一覧に出ない
        self.assertIn("0 件", again.stdout)


if __name__ == "__main__":
    unittest.main()
