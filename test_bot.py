import io, json, shutil, tempfile, time, unittest
from pathlib import Path
from unittest import mock
import bot

class Desk(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(bot, "__file__", str(self.tmp / "bot.py")); p.start()
        self.addCleanup(p.stop); self.addCleanup(shutil.rmtree, self.tmp)
    def state(self):
        return json.loads((self.tmp / "data_demo/state.json").read_text())
    def test_buy_then_exit(self):
        bot.run(True, True); self.assertEqual(len(self.state()["positions"]), 1)
        bot.run(True, False); self.assertEqual([f["side"] for f in self.state()["fills"]], ["BUY", "SELL"])
    def test_stop_loss(self):
        bot.run(True, True)
        s = self.state(); m = next(iter(s["positions"])); s["positions"][m]["stop"] = 1e12
        (self.tmp / "data_demo/state.json").write_text(json.dumps(s))
        bot.run(True, True)
        self.assertEqual(self.state()["fills"][-1]["why"], "stop")
        self.assertNotIn(m, self.state()["positions"])
    def test_kill_file_blocks_buys(self):
        (self.tmp / "data_demo").mkdir(); (self.tmp / "data_demo/KILL").touch()
        bot.run(True, True); self.assertEqual(self.state()["fills"], [])
    def test_coinbase_parsing(self):
        def fake(req, timeout):
            from urllib.parse import urlparse, parse_qs
            from datetime import datetime
            q = parse_qs(urlparse(req.full_url).query)
            a, b = (int(datetime.fromisoformat(q[k][0].replace("Z", "+00:00")).timestamp()) for k in ("start", "end"))
            rows = [[t, 9, 11, 10, 10.5, 1] for t in range(b, a - 1, -bot.BAR) if t <= time.time()]
            return io.BytesIO(json.dumps(rows).encode())
        with mock.patch("urllib.request.urlopen", fake), mock.patch("time.sleep"):
            bars = bot.candles("BTC-USD", False)
        self.assertGreater(len(bars), 2300)
        self.assertEqual(bars[-1][1:], [10, 11, 9, 10.5])
        self.assertTrue(all(y[0] - x[0] == bot.BAR for x, y in zip(bars, bars[1:])))

if __name__ == "__main__":
    unittest.main()
