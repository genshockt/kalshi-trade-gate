"""End-to-end CLI tests against the mock snapshot, using a throwaway state dir."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import ROOT, RULES

def _write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def _read_json(path):
    with open(path) as fh:
        return json.load(fh)


GATE = os.path.join(ROOT, "order_gate.py")
GOOD = ["--ticker", "KXDEMOGAME-10DEC26-HOME", "--side", "yes", "--count", "10", "--price", "82",
        "--win-chance", "0.95", "--score", "9", "--evidence", "official data (test)"]


def gate(args, state, **env):
    e = dict(os.environ, TRADE_GATE_STATE=state, **env)
    e.pop("TRADE_GATE_CONFIG", None)
    return subprocess.run([sys.executable, GATE] + args, capture_output=True, text=True, env=e, cwd=state)


class TestCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_check_only_approves(self):
        r = gate(GOOD + ["--check-only"], self.state)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("GATE APPROVE_CHECK_ONLY", r.stdout)

    def test_execution_is_off_by_default(self):
        r = gate(GOOD, self.state)
        self.assertEqual(r.returncode, 2)
        self.assertIn("execution disabled", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.state, "ledger.json")))

    def test_rejection_exit_code_and_json(self):
        r = gate(["--ticker", "KXDEMOGAME-20DEC26-HOME", "--side", "yes", "--count", "10", "--price", "82",
                  "--win-chance", "0.95", "--score", "9", "--evidence", "x", "--check-only", "--json"], self.state)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["decision"], "REJECT")

    def test_missing_evidence_rejected(self):
        args = [a for a in GOOD]
        args[args.index("--evidence") + 1] = " "
        self.assertEqual(gate(args + ["--check-only"], self.state).returncode, 2)

    def test_unknown_market_is_a_data_error(self):
        r = gate(["--ticker", "NOPE-1", "--side", "yes", "--count", "1", "--price", "50", "--check-only"], self.state)
        self.assertEqual(r.returncode, 3)

    def test_places_through_order_command_only_when_enabled(self):
        rules = dict(RULES, execution_enabled=True)
        rpath = os.path.join(self.state, "rules.json")
        _write(rpath, json.dumps(rules))
        fake = os.path.join(self.state, "fake_order.py")
        _write(fake, "import os,sys\nprint('ok', sys.argv[1:], bool(os.environ.get('TRADE_GATE_PASS')))\n")
        r = gate(GOOD, self.state, TRADE_GATE_RULES=rpath, TRADE_GATE_ORDER_CMD=f"{sys.executable} {fake}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ledger = _read_json(os.path.join(self.state, "ledger.json"))
        self.assertEqual(len(ledger["orders"]), 1)
        self.assertTrue(os.path.exists(os.path.join(self.state, ".gate_pass")))

    def test_rejected_order_never_reaches_order_command(self):
        rules = dict(RULES, execution_enabled=True)
        rpath = os.path.join(self.state, "rules.json")
        _write(rpath, json.dumps(rules))
        marker = os.path.join(self.state, "called")
        fake = os.path.join(self.state, "fake_order.py")
        _write(fake, f"open({marker!r}, 'w').write('x')\n")
        bad = GOOD[:GOOD.index("--count") + 1] + ["500"] + GOOD[GOOD.index("--count") + 2:]
        r = gate(bad, self.state, TRADE_GATE_RULES=rpath, TRADE_GATE_ORDER_CMD=f"{sys.executable} {fake}")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(marker))

    def test_reset_requires_human_flag(self):
        self.assertEqual(gate(["--reset-drawdown-pause"], self.state).returncode, 2)
        self.assertEqual(gate(["--reset-drawdown-pause", "--human-reviewed"], self.state).returncode, 0)


if __name__ == "__main__":
    unittest.main()
