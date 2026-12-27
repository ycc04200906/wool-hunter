#!/usr/bin/env python3
"""Wool Hunter — a personal deal-hunting agent that lives on a Fly.io Sprite.

It judges promotions, coupons and hackathons the way a careful human would:
what does it really cost, what are the odds, where is the trap, and is it
worth your time? Verdicts and the entry ledger persist on the Sprite's disk.

Connector: set WOOL_GITHUB_GATEWAY to the Sprites gateway base URL for
the GitHub connector (the OAuth token never enters the Sprite). Wool
Hunter uses it to scan GitHub for fresh hackathon/deal repos. Without
it, the built-in rule engine still judges deals you paste in.
"""
import json
import os
import re
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LEDGER = DATA / "ledger.json"
PORT = int(os.environ.get("PORT", "8080"))

# Phrases that almost always mean "you are the product, or the prey".
RED_FLAGS = [
    ("刷单", "fake-order farming: account bans and frozen funds"),
    ("充值", "asks you to top up money first"),
    ("保证中奖", "guaranteed-win claims are a classic scam tell"),
    ("guaranteed win", "guaranteed-win claims are a classic scam tell"),
    ("验证码", "asks for a verification code — never share these"),
    ("身份证", "asks for your national ID number"),
    ("银行卡号", "asks for your bank card number"),
    ("多开", "multi-account abuse: platforms ban for this"),
    ("小号", "alt-account farming: platforms ban for this"),
    ("返利", "rebate schemes often pay early users with later users' money"),
    ("crypto deposit", "crypto deposit required"),
    ("usdt", "crypto payment required"),
    ("self-purchase", "self-purchases are disqualified in real contests"),
    ("自买", "self-purchases are disqualified in real contests"),
]

KIND_ODDS = {  # rough win probability for a competent single entry
    "hackathon": 0.04,
    "sweepstakes": 0.001,
    "coupon": 0.95,
    "cashback": 0.9,
    "referral": 0.5,
    "other": 0.05,
}


def load_ledger():
    if LEDGER.exists():
        try:
            return json.loads(LEDGER.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"entries": [], "saved_total": 0.0}


def save_ledger(state):
    DATA.mkdir(exist_ok=True)
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(LEDGER)


def evaluate(payload):
    title = str(payload.get("title", "")).strip()
    notes = str(payload.get("notes", ""))
    kind = str(payload.get("kind", "other")).lower()
    prize = float(payload.get("prize") or 0)
    cost = float(payload.get("cost") or 0)
    minutes = float(payload.get("minutes") or 30)
    deadline = str(payload.get("deadline", "")).strip()
    text = (title + " " + notes).lower()

    flags = [why for needle, why in RED_FLAGS if needle in text]
    odds = KIND_ODDS.get(kind, KIND_ODDS["other"])
    time_value = minutes / 60.0 * 15.0  # your hour is worth at least $15
    expected = prize * odds - cost - time_value

    days_left = None
    if deadline:
        try:
            days_left = (date.fromisoformat(deadline) - date.today()).days
        except ValueError:
            days_left = None

    score = 50
    score += 25 if cost == 0 else -min(30, cost)
    score += 15 if expected > 0 else -15
    score -= 25 * len(flags)
    if days_left is not None:
        score += 5 if days_left >= 2 else (-20 if days_left < 0 else -5)
    score = max(0, min(100, round(score)))

    if flags:
        verdict = "RUN. This smells like a trap."
    elif days_left is not None and days_left < 0:
        verdict = "Too late — the deadline already passed."
    elif score >= 70:
        verdict = "Graze here. Worth entering."
    elif score >= 45:
        verdict = "Meh. Only if you have spare time."
    else:
        verdict = "Skip it. The wool is not worth the shearing."

    reasons = []
    reasons.append(f"Expected value ≈ ${expected:,.2f} "
                   f"(prize ${prize:,.0f} × ~{odds:.1%} odds − ${cost:,.0f} cost "
                   f"− ${time_value:,.2f} of your time).")
    if cost == 0:
        reasons.append("Zero entry cost — downside is only your time.")
    if days_left is not None:
        reasons.append(f"Deadline in {days_left} day(s).")
    reasons += [f"Red flag: {f}." for f in flags]

    result = {
        "title": title, "kind": kind, "prize": prize, "cost": cost,
        "minutes": minutes, "deadline": deadline, "score": score,
        "verdict": verdict, "expected_value": round(expected, 2),
        "red_flags": flags, "reasons": reasons, "brain": "rule-engine",
    }
    ai = ask_model(result)
    if ai:
        result["ai_note"] = ai
        result["brain"] = "openrouter-connector"
    return result


def ask_model(result):
    """Optional: ask a model through the Sprites OpenRouter connector.

    The gateway attaches the credential outside the Sprite; this process
    never sees an API key. Any failure falls back to the rule engine.
    """
    gateway = os.environ.get("WOOL_OPENROUTER_GATEWAY", "").rstrip("/")
    model = os.environ.get("WOOL_MODEL", "")
    if not gateway or not model:
        return None
    prompt = (
        "You are Wool Hunter, a blunt sheep who judges promotions. "
        "In two sentences, tell the human whether to enter this and the "
        f"single biggest catch: {json.dumps(result, ensure_ascii=False)}"
    )
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 160,
    }).encode()
    req = urllib.request.Request(
        gateway + "/chat/completions", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def github_scan(query="hackathon"):
    """Scan GitHub for fresh hackathon/deal repos via the Sprites connector.

    The gateway attaches the OAuth credential outside the Sprite; this
    process never holds a GitHub token.
    """
    gateway = os.environ.get("WOOL_GITHUB_GATEWAY", "").rstrip("/")
    if not gateway:
        return {"ok": False, "error": "GitHub connector not configured"}
    q = urllib.parse.quote(f"{query} created:>2026-12-01")
    req = urllib.request.Request(
        f"{gateway}/search/repositories?q={q}&sort=stars&order=desc&per_page=5",
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "wool-hunter"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
    except Exception as exc:  # connector down: degrade, do not die
        return {"ok": False, "error": f"connector call failed: {exc}"}
    repos = [{
        "name": r["full_name"], "url": r["html_url"],
        "stars": r["stargazers_count"],
        "description": (r.get("description") or "")[:140],
        "updated": r["updated_at"][:10],
    } for r in data.get("items", [])]
    return {"ok": True, "via": "github-connector", "query": query,
            "total": data.get("total_count", 0), "repos": repos}


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wool Hunter — the deal-hunting sheep</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family: Georgia, 'Times New Roman', serif; color:#2b1608;
    background:
      repeating-linear-gradient(45deg,#7a0d0d 0 28px,#0d5c2e 28px 56px,#e8b10e 56px 70px,#123a6d 70px 98px);
    min-height:100vh; padding:18px; }
  .card { max-width:880px; margin:0 auto; background:#fff8e7; border:6px dashed #7a0d0d;
    border-radius:22px; padding:22px; box-shadow:0 18px 50px rgba(0,0,0,.45); }
  h1 { margin:0; font-size:clamp(30px,6vw,52px); letter-spacing:.5px; }
  .sub { font-style:italic; margin:6px 0 18px; }
  .sheep { font-size:64px; line-height:1; float:right; }
  label { display:block; font-weight:bold; margin:12px 0 4px; }
  input, select, textarea { width:100%; padding:11px; border:2px solid #2b1608;
    border-radius:10px; font:inherit; background:#fff; }
  .row { display:grid; grid-template-columns:1fr 1fr 1fr; gap:12px; }
  @media (max-width:640px){ .row{grid-template-columns:1fr;} .sheep{font-size:44px;} }
  button { margin-top:16px; width:100%; padding:14px; font:inherit; font-weight:bold;
    font-size:19px; color:#fff8e7; background:#0d5c2e; border:3px solid #2b1608;
    border-radius:12px; cursor:pointer; }
  button:active { transform:translateY(2px); }
  #verdict { display:none; margin-top:18px; padding:16px; border-radius:14px;
    background:#123a6d; color:#fff8e7; }
  #verdict .score { font-size:44px; font-weight:bold; }
  .flag { color:#ffd23f; font-weight:bold; }
  table { width:100%; border-collapse:collapse; margin-top:10px; font-size:15px; }
  td, th { border-bottom:1px solid #d8c9a3; padding:8px 4px; text-align:left; }
  .small { font-size:14px; opacity:.85; }
</style></head><body>
<div class="card">
  <div class="sheep" aria-hidden="true">🐑</div>
  <h1>Wool Hunter</h1>
  <p class="sub">薅羊毛，but make it honest. I live on a Fly.io Sprite, remember
  every deal you chase, and my API key never enters this machine — it stays
  outside, in the Sprites connector gateway.</p>

  <label>What is the deal / contest?</label>
  <input id="title" value="Fly.io Hack-mas — build a personal agent">
  <div class="row">
    <div><label>Kind</label><select id="kind">
      <option value="hackathon">Hackathon</option>
      <option value="sweepstakes">Sweepstakes</option>
      <option value="coupon">Coupon</option>
      <option value="cashback">Cashback</option>
      <option value="referral">Referral</option>
      <option value="other">Other</option></select></div>
    <div><label>Prize / value ($)</label><input id="prize" type="number" value="2500"></div>
    <div><label>Entry cost ($)</label><input id="cost" type="number" value="0"></div>
  </div>
  <div class="row">
    <div><label>Your time (minutes)</label><input id="minutes" type="number" value="120"></div>
    <div><label>Deadline</label><input id="deadline" type="date" value="2027-01-01"></div>
    <div><label>&nbsp;</label><button id="judge" style="margin:0">Judge it, sheep</button></div>
  </div>
  <label>Fine print / notes (paste the suspicious parts)</label>
  <textarea id="notes" rows="3">Free plan compute. AI tools allowed. One entry per person. Submit code link + demo before midnight PST Jan 1.</textarea>

  <div id="verdict"></div>

  <h2>GitHub wool radar (via Sprites connector)</h2>
  <p class="small">The sheep scans GitHub for fresh hackathon repos. The
  GitHub token lives in the connector gateway, never in this Sprite.</p>
  <button id="scan" style="background:#123a6d">Scan GitHub for hackathons</button>
  <div id="scanout"></div>

  <h2>The ledger (persisted on this Sprite)</h2>
  <p class="small" id="totals"></p>
  <table><thead><tr><th>Deal</th><th>Score</th><th>EV</th><th>Status</th><th></th></tr></thead>
  <tbody id="ledger"></tbody></table>
  <p class="small">Rule zero: never pay to win, never share codes, never farm
  alt accounts. If it needs your bank card before it pays you, it is not wool.</p>
</div>
<script>
const $ = id => document.getElementById(id);
async function refresh() {
  const s = await (await fetch('/api/state')).json();
  $('totals').textContent = s.entries.length + ' deal(s) tracked · $' +
    Number(s.saved_total).toFixed(2) + ' actually banked';
  $('ledger').innerHTML = s.entries.map(e =>
    `<tr><td>${e.title}</td><td>${e.score}/100</td><td>$${e.expected_value}</td>` +
    `<td>${e.status}</td><td><button data-done="${e.id}" style="width:auto;margin:0;padding:4px 10px;font-size:14px">done</button></td></tr>`
  ).join('') || '<tr><td colspan="5">No deals yet. The pasture is empty.</td></tr>';
  document.querySelectorAll('[data-done]').forEach(b => b.onclick = async () => {
    await fetch('/api/done', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({id:b.dataset.done})});
    refresh();
  });
}
$('judge').onclick = async () => {
  const payload = { title:$('title').value, kind:$('kind').value,
    prize:$('prize').value, cost:$('cost').value, minutes:$('minutes').value,
    deadline:$('deadline').value, notes:$('notes').value };
  const r = await (await fetch('/api/evaluate', {method:'POST',
    headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)})).json();
  const v = $('verdict'); v.style.display = 'block';
  v.innerHTML = `<div class="score">${r.score}/100</div><strong>${r.verdict}</strong>` +
    r.reasons.map(x => `<p>${x}</p>`).join('') +
    (r.ai_note ? `<p><em>Sheep says:</em> ${r.ai_note}</p>` : '') +
    `<p class="small">Brain: ${r.brain} · saved to ledger</p>`;
  refresh();
};
$('scan').onclick = async () => {
  const out = $('scanout'); out.innerHTML = '<p>Sniffing GitHub…</p>';
  const r = await (await fetch('/api/github-scan')).json();
  if (!r.ok) { out.innerHTML = '<p>Connector said: ' + r.error + '</p>'; return; }
  out.innerHTML = '<p class="small">' + r.total + ' fresh repos found via ' +
    r.via + '. Top grazing spots:</p>' + r.repos.map(x =>
    `<p>⭐ ${x.stars} <a href="${x.url}" target="_blank" rel="noopener">${x.name}</a>` +
    ` <span class="small">updated ${x.updated}</span><br>${x.description}</p>`).join('');
};
refresh();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        if self.path == "/api/state":
            self._json(load_ledger())
        elif self.path == "/api/github-scan":
            self._json(github_scan())
        elif self.path == "/health":
            self._json({"ok": True, "time": datetime.now().isoformat()})
        else:
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        if self.path == "/api/evaluate":
            result = evaluate(self._body())
            state = load_ledger()
            entry = dict(result, id=uuid.uuid4().hex[:8], status="tracking",
                         created=datetime.now().isoformat(timespec="seconds"))
            state["entries"] = [entry] + state["entries"][:49]
            save_ledger(state)
            self._json(result)
        elif self.path == "/api/done":
            wanted = self._body().get("id")
            state = load_ledger()
            for entry in state["entries"]:
                if entry["id"] == wanted:
                    entry["status"] = "done"
            save_ledger(state)
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    DATA.mkdir(exist_ok=True)
    print(f"Wool Hunter grazing on port {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
