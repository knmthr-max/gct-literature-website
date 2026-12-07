import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import process_batch as pb  # noqa: E402


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModelGuard(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.pop(pb.ALLOW_OTHER_MODEL_ENV, None)

    def tearDown(self):
        os.environ.pop(pb.ALLOW_OTHER_MODEL_ENV, None)
        if self.saved is not None:
            os.environ[pb.ALLOW_OTHER_MODEL_ENV] = self.saved

    def test_default_and_empty_model_are_allowed(self):
        pb.require_default_model(pb.DEFAULT_MODEL)
        pb.require_default_model("")

    def test_other_model_is_refused_unless_explicitly_allowed(self):
        with self.assertRaises(SystemExit) as ctx:
            pb.require_default_model("claude-opus-5-5")
        self.assertIn(pb.DEFAULT_MODEL, str(ctx.exception))
        os.environ[pb.ALLOW_OTHER_MODEL_ENV] = "1"
        pb.require_default_model("claude-opus-5-5")

    def test_call_claude_refuses_before_running_anything(self):
        with self.assertRaises(SystemExit):
            pb.call_claude("x", model="claude-sonnet-5-5")

    def test_status_report_expects_the_same_model(self):
        self.assertEqual(load("ps_guard", "portal_status.py").EXPECTED_MODEL, pb.DEFAULT_MODEL)


class ModelWarnings(unittest.TestCase):
    def make(self, rows, handled=None):
        tmp = pathlib.Path(tempfile.mkdtemp())
        (tmp / "master").mkdir()
        (tmp / "master" / "batch_cost_log.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        if handled:
            path = tmp / "processed" / "redo_backup"
            path.mkdir(parents=True)
            (path / "handled_batches.txt").write_text("\n".join(handled) + "\n", encoding="utf-8")
        return tmp

    def test_flags_other_model_and_zero_cost_but_not_old_or_handled_batches(self):
        ps = load("ps_warn", "portal_status.py")
        rows = [
            {"batch_id": "2026-09-27T00:00:00+00:00", "papers": 25, "model": "claude-haiku-4-5", "cost_usd": 0.1},   # 古い記録
            {"batch_id": "2026-11-09T00:00:00+00:00", "papers": 25, "model": pb.DEFAULT_MODEL, "cost_usd": 0.03},   # 正常
            {"batch_id": "2026-12-07T01:00:00+00:00", "papers": 30, "model": "claude-opus-5-5", "cost_usd": 0.0},   # 要警告
            {"batch_id": "2026-12-08T01:00:00+00:00", "papers": 10, "model": pb.DEFAULT_MODEL, "cost_usd": 0.0},    # 費用 0
            {"batch_id": "2026-12-09T01:00:00+00:00", "papers": 10, "model": "claude-opus-5-5", "cost_usd": 0.2},   # 確認済み
        ]
        warnings = ps.model_warnings(self.make(rows, handled=["2026-12-09T01:00:00+00:00"]))
        self.assertEqual([w[0] for w in warnings], ["2026-12-07T01:00:00+00:00", "2026-12-08T01:00:00+00:00"])
        self.assertIn("claude-opus-5-5", warnings[0][3])
        self.assertIn("費用が 0", warnings[1][3])

    def test_report_shows_ok_or_warning(self):
        ps = load("ps_render", "portal_status.py")
        tmp = self.make([{"batch_id": "2026-12-01T00:00:00+00:00", "papers": 5, "model": pb.DEFAULT_MODEL, "cost_usd": 0.01}])
        self.assertEqual(ps.model_warnings(tmp), [])


if __name__ == "__main__":
    unittest.main()
