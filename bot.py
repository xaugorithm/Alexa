#!/usr/bin/env python3
"""Paper-trading desk. No real orders, no API keys, standard library only."""
import argparse, json, math, random, time, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from statistics import NormalDist, fmean as mean, pstdev

CFG = json.loads(Path(__file__).with_name("config.json").read_text())
BAR, YEAR = 21600, 1460                      # 6-hour bars
COST = 2 * (CFG["fee"] + CFG["slippage"])    # doubled costs, per side
N = NormalDist()

# ---- Scout: price data ----
def candles(symbol, demo):
    now = int(time.time()) // BAR * BAR
    if demo:
        r, p, out = random.Random(symbol), 100.0, []
        for i in range(2400):
            o = p
            p *= math.exp(r.gauss(0.0002, 0.012))
            out.append([now - (2399 - i) * BAR, o, max(o, p) * 1.003, min(o, p) * 0.997, p])
        return out
    rows = {}
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for page in range(8):
        end = now + BAR - page * 300 * BAR
        url = (f"https://api.exchange.coinbase.com/products/{symbol}/candles"
               f"?granularity={BAR}&start={iso(end - 299 * BAR)}&end={iso(end)}")
        req = urllib.request.Request(url, headers={"User-Agent": "paper-desk"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as res:
                    data = json.load(res)
                break
            except OSError:
                if attempt == 2: raise
                time.sleep(2 * (attempt + 1))
        for t, low, high, op, close, _ in data:
            rows[t] = [t, op, high, low, close]
        time.sleep(0.3)
    if len(rows) < 1000 or max(rows) < now - BAR:
        raise SystemExit(f"{symbol}: price history is too short or out of date. Nothing was changed.")
    return [rows[t] for t in sorted(rows)]

def closed(bars):
    return [b for b in bars if b[0] + BAR <= time.time()]

# ---- Analyst: idea cards ----
def signal(kind, n, closes, i):
    if i < 200: return False
    w = closes[i - n + 1:i + 1]
    if kind == "trend":    return mean(w) > mean(closes[i - n * 4 + 1:i + 1])
    if kind == "momentum": return closes[i] > closes[i - n]
    if kind == "breakout": return closes[i] >= max(w) * 0.99
    return closes[i] < mean(w) - pstdev(w)   # reversion
IDEAS = [(k, n) for k in ("trend", "momentum", "breakout", "reversion") for n in (20, 50)]

# ---- Quant: backtest, enter on the next bar ----
def backtest(bars, kind, n):
    closes = [b[4] for b in bars]
    rets, trades, entry, armed = [0.0] * len(bars), [], None, True
    for i in range(200, len(bars) - 1):
        want = signal(kind, n, closes, i)
        if not want: armed = True
        _, op, _, low, close = bars[i + 1]
        nxt = bars[i + 2][1] if i + 2 < len(bars) else close
        if entry and not want:
            trades.append(op / entry - 1 - 2 * COST); rets[i + 1] -= COST; entry = None
        elif not entry and want and armed:
            entry = op; rets[i + 1] -= COST
        if entry:
            stop = entry * (1 - CFG["stop_pct"])
            if low <= stop:
                fill = min(op, stop)
                rets[i + 1] += fill / op - 1 - COST
                trades.append(fill / entry - 1 - 2 * COST); entry, armed = None, False
            else:
                rets[i + 1] += nxt / op - 1
    return rets, trades

def sharpe(x):
    return mean(x) / pstdev(x) if len(x) > 1 and pstdev(x) else 0.0

# ---- Skeptic: one failed gate kills ----
def judge(results, old):
    srs = [sharpe(r[200:]) for r, _ in results]
    every, tried = old + srs, len(old) + len(srs)
    sd, e, k = pstdev(every), 0.5772156649, max(tried, 2)
    bar = sd * ((1 - e) * N.inv_cdf(1 - 1 / k) + e * N.inv_cdf(1 - 1 / (k * math.e)))
    out = []
    for (r, tr), sr in zip(results, srs):
        x = r[200:]; half = len(x) // 2; s = pstdev(x) or 1; mu = mean(x)
        skew = mean(((v - mu) / s) ** 3 for v in x)
        kurt = mean(((v - mu) / s) ** 4 for v in x)
        den = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr * sr, 1e-9))
        st = {"sr": sr, "unseen": sharpe(r[int(len(r) * .7):]) * math.sqrt(YEAR),
              "t": sharpe(tr) * math.sqrt(len(tr)),
              "dsr": N.cdf((sr - bar) * math.sqrt(len(x) - 1) / den),
              "ret": math.prod(1 + v for v in x) - 1, "trades": len(tr)}
        fails = [name for name, ok in (
            ("unseen Sharpe", st["unseen"] >= 0.5), ("luck t-score", st["t"] > 3),
            ("deflated Sharpe", st["dsr"] >= 0.95), ("costs", st["ret"] > 0),
            ("100 trades", st["trades"] >= 100),
            ("both halves", sum(x[:half]) > 0 and sum(x[half:]) > 0)) if not ok]
        out.append({**st, "verdict": "KILL" if fails else "PASS", "why": ", ".join(fails)})
    return out

# ---- Risk, Executor, Auditor ----
def on_now(bars, v):
    c = [b[4] for b in closed(bars)]
    return signal(v["kind"], v["n"], c, len(c) - 1)

def run(demo, test):
    d = Path(__file__).with_name("data_demo" if demo else "data"); d.mkdir(exist_ok=True)
    f = d / "state.json"
    s = json.loads(f.read_text()) if f.exists() else {
        "cash": CFG["start_cash"], "peak": CFG["start_cash"], "day": "",
        "day_start": CFG["start_cash"], "ledger": {}, "positions": {}, "fills": [], "curve": []}
    held = [m for m in s["positions"] if m not in CFG["markets"]]
    market = {m: candles(m, demo) for m in CFG["markets"] + held}
    new = [(m, k, n) for m in CFG["markets"] for k, n in IDEAS if f"{m} {k} {n}" not in s["ledger"]]
    if new:  # each idea gets one exam; verdicts are kept
        res = [backtest(closed(market[m]), k, n) for m, k, n in new]
        for (m, k, n), v in zip(new, judge(res, [x["sr"] for x in s["ledger"].values() if "sr" in x])):
            s["ledger"][f"{m} {k} {n}"] = {**v, "market": m, "kind": k, "n": n}
    price = {m: b[-1][4] for m, b in market.items()}
    equity = lambda: s["cash"] + sum(p["qty"] * price.get(m, p["entry"]) for m, p in s["positions"].items())
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%d %H:%M UTC")

    def fill(m, side, qty, px, why):
        px *= 1 + CFG["slippage"] * (1 if side == "BUY" else -1)
        s["cash"] += (-1 if side == "BUY" else 1) * qty * px - qty * px * CFG["fee"]
        s["fills"].append({"time": stamp, "market": m, "side": side, "qty": qty, "price": px, "why": why})
        return px

    passed = {key for key, v in s["ledger"].items() if v["verdict"] == "PASS"}
    if test:
        passed = {max(s["ledger"], key=lambda key: s["ledger"][key]["unseen"])}
    today = now.strftime("%Y-%m-%d")
    if s["day"] != today:
        s["day"], s["day_start"] = today, s["curve"][-1][1] if s["curve"] else equity()
    stopped_now = set()
    for m, p in list(s["positions"].items()):          # exits run even when halted
        bars, v = market[m], s["ledger"][p["idea"]]
        low = min([b[3] for b in bars if b[0] > p.get("bar", p.get("checked", 0))] + [price[m]])
        stopped = low <= p["stop"]
        off = p["idea"] not in passed or not (test or on_now(bars, v))
        if stopped or off:
            fill(m, "SELL", p["qty"], min(price[m], p["stop"]) if stopped else price[m],
                 "stop" if stopped else "signal off")
            del s["positions"][m]
            if stopped:
                s.setdefault("blocked", []).append(p["idea"]); stopped_now.add(m)

    s["peak"] = max(s["peak"], equity())
    kill = d / "KILL"
    if equity() <= s["peak"] * (1 - CFG["max_drawdown"]) and not kill.exists():
        kill.write_text(f"{stamp}: drawdown limit hit\n")
    halted = kill.exists() or equity() <= s["day_start"] * (1 - CFG["daily_loss"])

    for key in sorted(passed):
        v = s["ledger"][key]; m = v["market"]
        if m not in market: continue
        on = test or on_now(market[m], v)
        if not on and key in s.get("blocked", []): s["blocked"].remove(key)
        if halted or not on or m in s["positions"] or m in stopped_now or m not in CFG["markets"] or key in s.get("blocked", []): continue
        qty = equity() * CFG["risk_per_trade"] / (price[m] * CFG["stop_pct"])
        qty = min(qty, s["cash"] / (price[m] * 1.01))
        if qty * price[m] < 10: continue
        px = fill(m, "BUY", qty, price[m], "TEST" if test else key)
        s["positions"][m] = {"idea": key, "qty": qty, "entry": px,
                             "stop": px * (1 - CFG["stop_pct"]), "bar": market[m][-1][0]}
    s["curve"] = (s["curve"] + [[stamp, round(equity(), 2)]])[-500:]
    tmp = d / "state.tmp"; tmp.write_text(json.dumps(s, indent=1)); tmp.replace(f)
    n_pass = sum(v["verdict"] == "PASS" for v in s["ledger"].values())
    brief = (f"{stamp}: {len(s['ledger'])} ideas tested, {n_pass} passed, "
             f"{len(s['positions'])} open, equity ${equity():,.2f}."
             + (" New orders are halted." if halted else ""))
    dashboard(d, s, brief, demo)
    print(brief, f"\nDashboard: {d / 'dashboard.html'}")

def dashboard(d, s, brief, demo):
    data = {"demo": demo, "start": CFG["start_cash"], "brief": brief, "markets": CFG["markets"],
            **{k: s[k] for k in ("cash", "curve", "positions", "ledger")}, "fills": s["fills"][-50:]}
    blob = json.dumps(data).replace("<", "\\u003c")
    (d / "dashboard.html").write_text(PAGE.replace("__DATA__", blob), encoding="utf-8")

PAGE = r"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper desk</title><style>
:root{color-scheme:light dark;--bg:#f3f6f8;--card:#fff;--ink:#14232d;--mut:#5b6f7d;--go:#08775c;--no:#b4233c}
@media(prefers-color-scheme:dark){:root{--bg:#101c25;--card:#1a2a36;--ink:#e3edf3;--mut:#91a7b6;--go:#52d6ae;--no:#ff7b8e}}
body{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;max-width:640px;margin:auto;padding:16px}
h1{font-size:42px;margin:0;font-variant-numeric:tabular-nums}h2{font-size:19px;margin:28px 0 8px}
.m{color:var(--mut)}.up{color:var(--go)}.dn{color:var(--no)}
.row{display:flex;gap:8px}.row button{flex:1}
button{font:inherit;color:inherit;background:var(--card);border:2px solid transparent;border-radius:10px;padding:8px}
button[aria-pressed=true]{border-color:var(--go)}
svg{width:100%;height:150px;background:var(--card);border-radius:10px;margin-top:8px}
details,.box{background:var(--card);border-radius:10px;padding:10px 12px;margin:6px 0}
summary{display:flex;justify-content:space-between;cursor:pointer}</style>
<h1 id="eq"></h1><div id="pl"></div><p class="m" id="status"></p>
<div class="row" id="tabs"></div><svg id="chart" viewBox="0 0 300 100" preserveAspectRatio="none" role="img" aria-label="Recent price"></svg><div class="m" id="range"></div>
<h2>Open positions</h2><div id="pos"></div>
<h2>Skeptic's ledger</h2><div class="row" id="filter"></div><div id="ledger"></div>
<h2>Journal</h2><div id="journal"></div>
<p class="m" id="brief"></p>
<script>
const D=__DATA__, $=id=>document.getElementById(id), price={}, hist={};
let market=D.markets[0], show="All";
const usd=x=>"$"+x.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
const api=p=>fetch("https://api.exchange.coinbase.com/products/"+p).then(r=>{if(!r.ok)throw 0;return r.json()});

function head(){
  let eq=D.cash, live=true;
  for(const[m,p] of Object.entries(D.positions)){eq+=p.qty*(price[m]||p.entry); if(!price[m])live=false}
  const diff=eq-D.start;
  $("eq").textContent=usd(eq);
  $("pl").className=diff<0?"dn":"up";
  $("pl").textContent=(diff<0?"-":"+")+usd(Math.abs(diff))+" since start"+(live?"":" (waiting for prices)");
  $("pos").innerHTML=Object.entries(D.positions).map(([m,p])=>{
    const c=price[m]||p.entry, g=(c-p.entry)*p.qty;
    return `<div class="box"><b>${m}</b> <span class="${g<0?"dn":"up"}">${g<0?"-":"+"}${usd(Math.abs(g))}</span><br>
    <span class="m">entry ${usd(p.entry)}, now ${usd(c)}, stop ${usd(p.stop)}</span></div>`}).join("")
    ||'<p class="m">None. The desk buys only when a passed idea signals.</p>';
}
function tabs(){
  $("tabs").innerHTML=D.markets.map(m=>`<button aria-pressed="${m==market}" data-m="${m}">${m.split("-")[0]}<br><b>${price[m]?usd(price[m]):"..."}</b></button>`).join("");
}
function chart(){
  const v=hist[market];
  if(!v){$("chart").innerHTML="";$("range").textContent=D.demo?"Live prices are off in demo mode.":"Loading chart...";return}
  const lo=Math.min(...v),hi=Math.max(...v),ch=(v.at(-1)/v[0]-1)*100;
  const pts=v.map((x,i)=>`${i*300/(v.length-1)},${95-(x-lo)/(hi-lo||1)*90}`).join(" ");
  $("chart").innerHTML=`<polyline points="${pts}" fill="none" stroke="var(--${ch<0?"no":"go"})" stroke-width="2" vector-effect="non-scaling-stroke"/>`;
  $("range").textContent=`Last 24 hours: ${ch.toFixed(2)}%. Low ${usd(lo)}, high ${usd(hi)}.`;
}
function ledger(){
  $("filter").innerHTML=["All",...D.markets].map(m=>`<button aria-pressed="${m==show}" data-f="${m}">${m.split("-")[0]}</button>`).join("");
  $("ledger").innerHTML=Object.entries(D.ledger).filter(([k,x])=>show=="All"||x.market==show)
   .sort((a,b)=>b[1].unseen-a[1].unseen).map(([k,x])=>{
    const gates=[["Unseen Sharpe (0.5+)",x.unseen.toFixed(2),"unseen Sharpe"],["Luck t-score (over 3)",x.t.toFixed(2),"luck t-score"],
      ["Deflated Sharpe (0.95+)",x.dsr.toFixed(2),"deflated Sharpe"],["Return after costs",(x.ret*100).toFixed(1)+"%","costs"],
      ["Trades (100+)",x.trades,"100 trades"],["Both halves profit","","both halves"]];
    const failed=x.why?x.why.split(", "):[];
    return `<details><summary><span>${k}</span><b class="${x.verdict=="PASS"?"up":"dn"}">${x.verdict} ${6-failed.length}/6</b></summary>`+
      gates.map(([n,v,id])=>`<div class="${failed.includes(id)?"dn":"up"}">${failed.includes(id)?"✗":"✓"} ${n} ${v}</div>`).join("")+"</details>"}).join("");
}
function tick(){
  const now=new Date(), next=new Date(now); next.setUTCSeconds(0,0);
  do next.setUTCMinutes(next.getUTCMinutes()+1); while(next.getUTCMinutes()%15!=7);
  const s=Math.floor((next-now)/1000);
  $("status").textContent=`Next scheduled run in ${Math.floor(s/3600)}h ${Math.floor(s/60)%60}m ${s%60}s`;
}
async function prices(){
  if(D.demo)return;
  await Promise.all([...new Set([...D.markets,...Object.keys(D.positions)])].map(async m=>{
    try{price[m]=+(await api(m+"/ticker")).price}catch(e){}}));
  head();tabs();
}
async function history(){
  const m=market; if(D.demo)return;
  try{const r=await api(m+"/candles?granularity=900"); hist[m]=r.slice(0,96).reverse().map(c=>c[4]); chart()}
  catch(e){if(m==market)$("range").textContent="Chart unavailable. Tap the market to retry."}
}
document.addEventListener("click",e=>{const b=e.target.closest("button"); if(!b)return;
  if(b.dataset.m){market=b.dataset.m;tabs();chart();history()} else {show=b.dataset.f;ledger()}});
$("journal").innerHTML=[...D.fills].reverse().map(f=>`<div class="box"><b>${f.side} ${f.market}</b> at ${usd(f.price)}<br><span class="m">${f.time}, ${f.why}</span></div>`).join("")||'<p class="m">No trades yet.</p>';
$("brief").textContent="Last bot run: "+D.brief+(D.demo?" DEMO, made-up prices.":"");
head();tabs();chart();ledger();tick();prices();history();
setInterval(tick,1000);setInterval(prices,10000);setInterval(history,300000);
setTimeout(()=>location.reload(),900000);
</script>"""

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--demo", action="store_true", help="made-up prices, no internet")
    a.add_argument("--test-trade", action="store_true", help="force a paper buy to test the plumbing")
    args = a.parse_args()
    if args.test_trade and not args.demo: a.error("--test-trade only works with --demo")
    run(args.demo, args.test_trade)
