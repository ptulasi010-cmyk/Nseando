from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
SCRIPT = "\n".join(re.findall(r"<script>(.*?)</script>", HTML, re.S))


class DashboardStructureTests(unittest.TestCase):
    def test_required_elements_exist(self) -> None:
        for el_id in ("sb-pop", "sb-basis", "sb-basis-note", "sb-payoff", "profile-status",
                      "profile-cards", "profile-rows", "ivp-spot"):
            with self.subTest(id=el_id):
                self.assertIn(f'id="{el_id}"', HTML)

    def test_no_raw_fetch_bypasses_token_helper(self) -> None:
        raw = [m.start() for m in re.finditer(r"(?<!\w)fetch\(", SCRIPT)]
        # The only raw fetch calls are inside apiFetch itself.
        helper_start = SCRIPT.index("async function apiFetch")
        helper_end = SCRIPT.index("function esc(")
        outside = [i for i in raw if not (helper_start <= i < helper_end)]
        self.assertEqual(outside, [])

    def test_inserted_api_values_are_escaped(self) -> None:
        self.assertIn("function esc(", SCRIPT)
        for fn in ("renderPayoffTable", "loadOiProfile", "loadIvProfile"):
            with self.subTest(fn=fn):
                body = SCRIPT[SCRIPT.index(f"function {fn}") if f"function {fn}" in SCRIPT else SCRIPT.index(f"async function {fn}"):]
                self.assertIn("esc(", body[:1500])

    def test_pricing_basis_labels_cover_every_backend_value(self) -> None:
        for basis in ("CHAIN", "SAMPLE_CHAIN", "BSM_MODEL", "USER_INPUT", "MIXED", "UNKNOWN"):
            self.assertIn(f"{basis}:", SCRIPT)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class DashboardRenderTests(unittest.TestCase):
    def _run(self, body: str) -> dict:
        harness = r"""
        const els = {};
        function el(id) { if (!els[id]) els[id] = { id, textContent: '', innerHTML: '', className: '' }; return els[id]; }
        global.document = { getElementById: el };
        global.window = { prompt: () => null, addEventListener: () => {} };
        global.navigator = { serviceWorker: { register: () => Promise.resolve() } };
        global.sessionStorage = { getItem: () => null, setItem: () => {} };
        global.location = { hostname: "127.0.0.1", protocol: "http:", origin: "http://127.0.0.1:8000", href: "http://127.0.0.1:8000/" };
        global.localStorage = { getItem: () => null, setItem: () => {} };
        """ + SCRIPT + "\n" + body + r"""
        process.stdout.write(JSON.stringify(els));
        """
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(harness)
            path = fh.name
        try:
            out = subprocess.run(["node", path], capture_output=True, text=True, timeout=30)
        finally:
            Path(path).unlink(missing_ok=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_basis_warning_for_model_prices(self) -> None:
        els = self._run("renderBasis({pricing_basis: 'BSM_MODEL', probability_of_profit: {pop: 0.4225}});")
        self.assertIn("Model prices", els["sb-basis"]["textContent"])
        self.assertEqual(els["sb-basis"]["className"], "val neg")
        self.assertEqual(els["sb-pop"]["textContent"], "42.3%")  # 42.25 rounds half-up

    def test_chain_basis_is_marked_positive(self) -> None:
        els = self._run("renderBasis({pricing_basis: 'CHAIN'});")
        self.assertEqual(els["sb-basis"]["className"], "val pos")

    def test_payoff_table_escapes_and_colours(self) -> None:
        els = self._run("renderPayoffTable([{move_pct: '5', spot: '24500', expiry_pnl_inr: '-100'},"
                        "{move_pct: '<b>x', spot: '1', expiry_pnl_inr: '250'}]);")
        html = els["sb-payoff"]["innerHTML"]
        self.assertIn('class="neg"', html)
        self.assertIn('class="pos"', html)
        self.assertNotIn("<b>x", html)
        self.assertIn("&lt;b&gt;x", html)


if __name__ == "__main__":
    unittest.main()
