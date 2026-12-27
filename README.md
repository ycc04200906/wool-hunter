# Wool Hunter 🐑

A personal deal-hunting agent that lives on a Fly.io Sprite, built for
Hack-mas 2026. Paste in any promotion, coupon or hackathon; Wool Hunter
scores it (expected value, real cost, deadline, scam red flags), gives a
blunt verdict, and keeps a persistent ledger of every deal you chase on the
Sprite's disk.

**Connector:** the **GitHub** Sprites connector. Wool Hunter scans GitHub
for fresh hackathon/deal repos through the connector gateway; the OAuth
token never enters the Sprite. Without the connector configured, a
built-in rule engine still judges deals you paste in — the agent
degrades, it does not die.

**Live demo:** https://wool-hunter-canie.sprites.app

## Run locally

```bash
python3 app.py            # http://localhost:8080
```

No dependencies. Python 3.9+ standard library only.

## Run on a Sprite

1. Create a Sprite and copy `app.py` into it.
2. In the Fly.io dashboard, connect the GitHub connector and grant this
   Sprite access (deny-by-default: grant explicitly).
3. Start the agent with the gateway base URL:

```bash
WOOL_GITHUB_GATEWAY=http://sprite.internal/v1/gateway/github/<connection_id> \
PORT=8080 python3 app.py
```

5. Register it as the Sprite's `http` service on port 8080 and make the
   URL public for the demo.

## Why this exists

"Free money" offers are a minefield: fake-order farming, top-up traps,
alt-account bans, coupons that cost more than they save. Wool Hunter does
the arithmetic out loud — prize × honest odds − cost − your time — and
refuses the traps by name, in Chinese and English.

Rule zero: never pay to win, never share verification codes, never farm
alt accounts.
