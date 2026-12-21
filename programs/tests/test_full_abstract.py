"""AI に渡す抄録は、切り詰めず全文にする(2026-12-21 の方針。docs/decisions/2026-12-21_full_abstract_to_ai.md)。"""
from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
NAMES = ["classify_design", "extract_attributes", "extract_case_attributes", "screen_cns_gct", "screen_by_criteria"]
END = "ENDMARKER_CONCLUSION"
LONG = "x" * 6000 + END


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(module)
    return module


class FullAbstractTests(unittest.TestCase):
    def test_no_abstract_slicing_in_sources(self):
        for name in NAMES:
            text = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"abstract[^\n]*\[:\d+\]", text), f"{name}: abstract is truncated")

    def test_prompts_contain_the_end_of_a_long_abstract(self):
        row = {"pmid": "1", "title": "t", "abstract": LONG, "types": [], "design": "観察研究"}
        self.assertIn(END, load("classify_design").prompt_for([row]))
        self.assertIn(END, load("extract_attributes").prompt_for("観察研究", [row]))
        self.assertIn(END, load("extract_case_attributes").prompt_for([row]))
        self.assertIn(END, load("screen_cns_gct").prompt_for([row]))
        self.assertIn(END, load("screen_by_criteria").prompt_for([row]))


if __name__ == "__main__":
    unittest.main()
