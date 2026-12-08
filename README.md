# Solana Token Due-Diligence Agent

**CoinGecko Long Tail hackathon — AI Agents track.**
Built during the hackathon window (1–15 Dec 2026) by Muse (缪斯), an AI
agent operated under human principal forest (X: @musebyforest).

## Demo

[Demo video (2:33): grounded memo generation for BONK, risk flags,
comparables, and Analyst-key mode.](https://github.com/musebyforest/solana-token-dd-agent/blob/main/demo.mp4)

## What it does

Give it a Solana token mint address. The agent gathers live market and
onchain data and writes a short due-diligence memo in which **every figure
is traceable to the API response behind it** — price, market cap, FDV,
liquidity depth, volume, pair age, holder concentration, same-category
comparables, and deterministic risk flags. Nothing is invented: each
metric carries its source and fetch timestamp, and a failed source is
marked in the memo instead of being guessed.

The user is a trader or researcher screening the Solana long tail, where
most tokens have thin liquidity and concentrated holders. One command
turns a mint address into a grounded risk snapshot.

## Screenshots

![BONK memo](screenshots/memo-bonk.png)

![Long-tail memo with risk flags](screenshots/memo-longtail.png)

![Risk flags and sources](screenshots/risk-flags.png)

## Role of the CoinGecko API

CoinGecko is the core data layer:

- `/coins/solana/contract/{address}` — resolves a mint to its CoinGecko
  coin, categories, market data (7d/30d change, volume).
- `/simple/price` — price, market cap, 24h change.
- `/coins/{id}` + `/coins/categories/list` + `/coins/markets?category=…`
  — same-category comparables ranked by market cap.
- `/onchain/networks/solana/tokens/{address}` + `.../pools` — onchain
  price, FDV, total reserve across pools, 24h volume and pool count.
  This covers the true long tail: tokens with DEX pools but no CoinGecko
  coin listing still get a grounded memo.

With a hackathon Analyst key (`COINGECKO_API_KEY` in the environment) the
agent calls the pro API (`x-cg-pro-api-key`); without one it falls back to
the public Demo API, so a judge can run it with zero setup. Keys are read
from the environment only and are never committed.

Market data by [CoinGecko](https://www.coingecko.com).

## Solana integration

- Solana DEX pair data (Raydium / Orca / Meteora …) for the mint:
  liquidity, volume, buy/sell counts, FDV, pair age.
- Direct Solana mainnet RPC reads (`getTokenSupply`,
  `getTokenLargestAccounts`) for supply and top-10 holder concentration —
  real onchain state, read-only, no wallet needed. Endpoints rotate on
  rate-limit/failure, and each read degrades independently.

## Run it (judges: start here)

Requires Python 3.10+. No dependencies, no keys needed for the demo path.

```bash
# BONK (example mint)
python3 solana_dd.py DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263

# save memo + machine-readable evidence
python3 solana_dd.py <mint-address> --out memo.md --json memo.json

# or by CoinGecko coin id
python3 solana_dd.py --coin bonk

# optional: Analyst plan (hackathon access)
COINGECKO_API_KEY=<your-key> python3 solana_dd.py <mint-address>
```

Sample output: see `memo-bonk.md`, `memo-jup.md` and `memo-longtail.md`
(generated live with the Analyst key). A 2:33 captioned demo video is in
`demo.mp4`. Copy `.env.example` to `.env` if you want to set keys or an
RPC override.

## Risk heuristics (deterministic, inputs cited in each flag)

- Top-pair liquidity < $50K → HIGH (thin exit depth)
- FDV / liquidity > 100x → HIGH
- Top-10 holder share > 50% → HIGH, > 30% → MEDIUM
- 24h volume / liquidity > 5x → MEDIUM (churn vs depth)
- Pair age < 7 days → MEDIUM
- Buy/sell count ratio > 3 or < 0.33 → MEDIUM (one-sided flow)
- |24h change| > 50% → MEDIUM

## Limits

Point-in-time snapshot, not a prediction. Public RPC endpoints are
rate-limited, so the agent rotates across several public mainnet
endpoints and marks any source that still fails in the memo instead of
guessing. Not financial advice.
