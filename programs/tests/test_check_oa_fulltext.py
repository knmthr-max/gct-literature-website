from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(module)
    return module


def epmc(pmid, oa="N", in_pmc="N", in_epmc="N", codes=(), license_=""):
    return {"pmid": pmid, "pmcid": "PMC1" if in_pmc == "Y" else "", "isOpenAccess": oa, "inPMC": in_pmc,
            "inEPMC": in_epmc, "license": license_, "abstractText": "must not be stored",
            "fullTextUrlList": {"fullTextUrl": [{"availabilityCode": c, "site": "x", "documentStyle": "html",
                                                 "url": "https://example.org"} for c in codes]}}


class CheckOaFulltextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.oa = load("check_oa_fulltext")

    def test_classify(self):
        c = lambda r: self.oa.classify(self.oa.compact(r))  # noqa: E731
        self.assertEqual(c(epmc("1", oa="Y", in_pmc="Y", in_epmc="Y", codes=("OA",), license_="cc by")), "oa_subset")
        self.assertEqual(c(epmc("2", in_pmc="Y", in_epmc="Y", codes=("F",))), "free_not_oa")
        self.assertEqual(c(epmc("3", codes=("S", "F"))), "free_elsewhere")
        self.assertEqual(c(epmc("4", codes=("S",))), "no_free")
        self.assertEqual(self.oa.classify({"pmid": "5", "not_found": True}), "not_found")
        self.assertEqual(self.oa.classify(None), "not_found")

    def test_compact_drops_text(self):
        rec = self.oa.compact(epmc("1", oa="Y", license_="cc by"))
        self.assertNotIn("abstractText", json.dumps(rec))
        self.assertEqual(rec["license"], "cc by")

    def test_query(self):
        self.assertEqual(self.oa.query_for(["1", "2"]), "(EXT_ID:1 OR EXT_ID:2) AND SRC:MED")

    def make_papers(self, root: Path):
        papers = [
            {"pmid": "1", "year": 2020, "tags": ["症例報告・集積"], "doi": "10.1/a", "journal": "J"},
            {"pmid": "2", "year": 2021, "tags": ["RCT"], "doi": "", "journal": "J"},
            {"pmid": "3", "year": 2015, "tags": ["RCT"], "doi": "10.1/c", "journal": "J"},
            {"pmid": "4", "year": 2019, "tags": [], "doi": "", "journal": "J"},
            {"pmid": "9", "year": 2019, "tags": ["RCT"], "relevance_status": "excluded"},  # 対象外は数えない
        ]
        path = root / "papers.json"
        path.write_text(json.dumps(papers), encoding="utf-8")
        return path

    def test_fetch_resumes_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            papers = self.make_papers(root)
            out = root / "fulltext" / "oa_status.jsonl"
            responses = {"resultList": {"result": [epmc("1", oa="Y", in_pmc="Y"), epmc("2", codes=("S",)),
                                                   epmc("3", in_pmc="Y")]}}
            with mock.patch.object(self.oa, "search", return_value=responses) as search, \
                    mock.patch.object(self.oa, "PAUSE", 0), redirect_stdout(io.StringIO()):
                self.oa.main(["fetch", "--papers", str(papers), "--out", str(out)])
                self.oa.main(["fetch", "--papers", str(papers), "--out", str(out)])  # 2回目は何もしない
            self.assertEqual(search.call_count, 1)
            self.assertEqual(sorted(search.call_args[0][0]), ["1", "2", "3", "4"])
            status = self.oa.load_status(out)
            self.assertTrue(status["4"]["not_found"])
            self.assertNotIn("9", status)

            targets = root / "targets.tsv"
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.oa.main(["summary", "--papers", str(papers), "--out", str(out), "--targets-out", str(targets)])
            self.assertIn("| 合計 | 4 | 1 | 1 | 0 | 1 | 1 | 25.0 |", buf.getvalue())
            rows = [line.split("\t") for line in targets.read_text(encoding="utf-8").splitlines()[1:]]
            # OA以外の3件を、研究デザインの優先順(RCT→タグなし)・新しい順で
            self.assertEqual([r[1] for r in rows], ["2", "3", "4"])
            self.assertEqual([r[5] for r in rows], ["no_free", "free_not_oa", "not_found"])

    def test_ris_author(self):
        self.assertEqual(self.oa.ris_author("DeCamp MM"), "DeCamp, MM")
        self.assertEqual(self.oa.ris_author("van der Berg JA"), "van der Berg, JA")
        self.assertEqual(self.oa.ris_author("Children's Oncology Group"), "Children's Oncology Group")
        self.assertEqual(self.oa.ris_author("Whitmore WF Jr"), "Whitmore, WF, Jr")
        self.assertEqual(self.oa.ris_author("Shih IeM"), "Shih, IeM")
        self.assertEqual(self.oa.ris_author("Study Team"), "Study Team")
        self.assertIsNone(self.oa.ris_author("et al."))

    def test_endnote_export_is_incremental(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            papers_path = self.make_papers(root)
            out = root / "oa_status.jsonl"
            recs = [self.oa.compact(epmc("1", oa="Y", in_pmc="Y")), self.oa.compact(epmc("2", codes=("S",))),
                    self.oa.compact(epmc("3", in_pmc="Y"))]  # 4 は Europe PMC 未確認
            out.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
            ris_dir = root / "endnote"
            run = lambda d: self.oa.main(["endnote", "--papers", str(papers_path), "--out", str(out),  # noqa: E731
                                          "--ris-dir", str(ris_dir), "--chunk", "1", "--date", d])
            with redirect_stdout(io.StringIO()):
                run("2026-12-01")
            files = sorted(p.name for p in ris_dir.glob("*.ris"))
            self.assertEqual(files, ["endnote_2026-12-01_01.ris", "endnote_2026-12-01_02.ris"])
            ris = (ris_dir / files[0]).read_bytes().decode("utf-8")
            self.assertTrue(ris.startswith("TY  - JOUR\r\n"))
            self.assertIn("AN  - 2\r\n", ris)
            self.assertIn("UR  - https://pubmed.ncbi.nlm.nih.gov/2/\r\n", ris)
            self.assertIn("LB  - 2026-12-01_01\r\n", ris)
            self.assertTrue(ris.endswith("ER  - \r\n"))
            self.assertIn("AN  - 3\r\n", (ris_dir / files[1]).read_bytes().decode("utf-8"))
            # 2回目: 新しく確認された 4 だけを書く(OAサブセットの 1 は書かない)。新規が無ければ何も作らない
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"pmid": "4", "not_found": True}) + "\n")
            with redirect_stdout(io.StringIO()):
                run("2026-12-08")
                run("2026-12-15")
            later = sorted(p.name for p in ris_dir.glob("*.ris") if "12-01" not in p.name)
            self.assertEqual(later, ["endnote_2026-12-08_01.ris"])
            manifest = (ris_dir / "exported.tsv").read_text(encoding="utf-8").splitlines()
            self.assertEqual([r.split("\t")[0] for r in manifest[1:]], ["2", "3", "4"])


if __name__ == "__main__":
    unittest.main()
