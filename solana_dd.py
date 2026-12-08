#!/usr/bin/env python3
"""Solana Token Due-Diligence Agent — CoinGecko Long Tail (AI Agents track).

Give it a Solana token mint address (or a CoinGecko coin id). It gathers
live market + onchain data and writes a short due-diligence memo in which
every figure is traceable to the API response behind it. No number in the
memo is invented: each metric carries its source and fetch timestamp.

Data sources (all free; CoinGecko Analyst key optional):
  * CoinGecko API  — price / market cap / 24h change, coin metadata,
    categories and same-category comparables. Uses the Analyst pro API
    when COINGECKO_API_KEY is set, otherwise the public Demo API.
  * DexScreener    — Solana DEX pairs: liquidity, volume, txns, FDV,
    pair age (the onchain long tail CoinGecko also indexes).
  * Solana RPC     — token supply + largest token accounts for holder
    concentration (public mainnet-beta endpoint, read-only).

Usage:
  python3 solana_dd.py <mint-address> [--out memo.md] [--json memo.json]
  python3 solana_dd.py --coin bonk

Exit code 0 on success. Network failures degrade gracefully: the memo
marks the missing source instead of guessing.
"""

import argparse
import base64
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) solana-dd-agent/0.1",
      "Accept": "application/json"}
SOLANA_RPC = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
# Public mainnet endpoints rotated on rate-limit/failure; env override stays
# first. (publicnode/ankr/drpc dropped 2026-12: they now gate these methods
# behind personal keys or paid plans.)
SOLANA_RPCS = [SOLANA_RPC,
               "https://solana.api.onfinality.io/public"]


def fetch_json(url, headers=None, data=None, timeout=25):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})}, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def cg_get(path):
    """CoinGecko GET: Analyst pro API if a key is configured, else Demo API.
    One retry on timeout — the pro API occasionally stalls on first hit."""
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if key:
        url, hdrs, label = (f"https://pro-api.coingecko.com/api/v3{path}",
                            {"x-cg-pro-api-key": key}, "CoinGecko Analyst API")
    else:
        demo_key = os.environ.get("COINGECKO_DEMO_API_KEY", "").strip()
        url = f"https://api.coingecko.com/api/v3{path}"
        hdrs = {"x-cg-demo-api-key": demo_key} if demo_key else {}
        label = "CoinGecko Demo API"
    try:
        return fetch_json(url, headers=hdrs, timeout=40), label
    except (TimeoutError, urllib.error.URLError):
        time.sleep(3)
        return fetch_json(url, headers=hdrs, timeout=40), label


def solana_rpc_batch(calls):
    body = json.dumps([{"jsonrpc": "2.0", "id": i + 1, "method": mth, "params": prm}
                       for i, (mth, prm) in enumerate(calls)]).encode()
    last = None
    for attempt, endpoint in enumerate(SOLANA_RPCS):
        if attempt:
            time.sleep(2 * attempt)
        try:
            out = fetch_json(endpoint, headers={"Content-Type": "application/json"},
                             data=body, timeout=40)
            by_id = {r.get("id"): r for r in out}
            results = []
            for i in range(len(calls)):
                r = by_id.get(i + 1) or {}
                if "error" in r:
                    raise RuntimeError(str(r["error"])[:200])
                results.append(r.get("result"))
            return results
        except Exception as e:
            last = e
    raise last


def solana_rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    # Two rounds over the endpoints: public mainnet rate-limits expensive
    # calls (getTokenLargestAccounts) per method, so a spaced retry often
    # succeeds where an immediate one 429s.
    for round_ in range(2):
        for attempt, endpoint in enumerate(SOLANA_RPCS):
            if round_ or attempt:
                time.sleep(4 * (round_ + 1) + 2 * attempt)
            try:
                out = fetch_json(endpoint, headers={"Content-Type": "application/json"},
                                 data=body, timeout=40)
                if "error" in out:
                    raise RuntimeError(str(out["error"])[:200])
                return out.get("result")
            except Exception as e:
                last = e
    raise last


def largest_via_program_accounts(mint):
    """Holder concentration fallback: fetch every SPL token account for the
    mint with dataSlice limited to the amount field (offset 64, u64 LE),
    then shape the top-20 amounts like getTokenLargestAccounts' result.
    Single attempt on the primary endpoint — this call is heavy and public
    endpoints reject it for mints with very many accounts."""
    # Classic SPL Token and Token-2022 both lay out token accounts with the
    # mint pubkey first and the u64 amount at offset 64; try both programs
    # (new long-tail mints are often Token-2022). No dataSize filter:
    # Token-2022 accounts with extensions are larger than 165 bytes.
    accts = []
    last_err = None
    for program in ("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"):
        body = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "getProgramAccounts",
            "params": [program, {
                "encoding": "base64",
                "dataSlice": {"offset": 64, "length": 8},
                "filters": [{"memcmp": {"offset": 0, "bytes": mint}}],
            }],
        }).encode()
        try:
            # Streamed read with retries across endpoints: mints with
            # millions of holders return ~500MB here, and one-shot reads
            # truncate; some endpoints also cut long responses early.
            out = None
            for endpoint in (SOLANA_RPC, "https://solana.api.onfinality.io/public"):
                for _try in range(2):
                    try:
                        req = urllib.request.Request(
                            endpoint, data=body,
                            headers={**UA, "Content-Type": "application/json"})
                        chunks = []
                        with urllib.request.urlopen(req, timeout=300) as resp:
                            while True:
                                chunk = resp.read(1 << 20)
                                if not chunk:
                                    break
                                chunks.append(chunk)
                        out = json.loads(b"".join(chunks).decode())
                        break
                    except Exception as e:
                        last_err = e
                        time.sleep(5)
                if out is not None:
                    break
            if out is None:
                raise RuntimeError(str(last_err)[:200])
            if "error" in out:
                raise RuntimeError(str(out["error"])[:200])
            accts = out.get("result") or []
            if accts:
                break
        except Exception as e:
            last_err = e
    if not accts:
        raise RuntimeError(f"no token accounts returned ({last_err})")
    amounts = []
    for a in accts:
        raw = base64.b64decode(((a.get("account") or {}).get("data") or [""])[0])
        if len(raw) == 8:
            amounts.append(struct.unpack("<Q", raw)[0])
    amounts.sort(reverse=True)
    # uiAmount needs decimals; caller divides by supply_ui, so return raw
    # amounts scaled by the same factor via a supply-relative trick: store
    # raw amounts and let the caller convert with supply raw amount.
    return {"value": [{"uiAmount": None, "amount_raw": amt} for amt in amounts[:20]],
            "holders_total": len(amounts),
            "amounts_raw_top": amounts[:20]}


def holder_concentration(supply, largest):
    """Holder-concentration metrics from getTokenSupply + getTokenLargestAccounts
    (or the getProgramAccounts fallback shape). Returns a dict of metrics;
    missing/zero inputs yield missing keys rather than crashes."""
    out = {}
    supply_val = (supply or {}).get("value") or {}
    supply_ui = supply_val.get("uiAmount")
    if supply_ui is None:
        supply_ui = (supply or {}).get("uiAmount")
    if supply_ui is not None:
        out["supply_ui"] = supply_ui
    supply_raw = supply_val.get("amount")
    raw_top = (largest or {}).get("amounts_raw_top")
    if raw_top and supply_raw:
        # Program-accounts fallback: raw amounts over raw supply.
        total_raw = int(supply_raw)
        if total_raw > 0:
            out["top10_holder_share"] = sum(raw_top[:10]) / total_raw
            out["largest_account_share"] = raw_top[0] / total_raw
            holders_total = (largest or {}).get("holders_total")
            if holders_total is not None:
                out["holders_total"] = holders_total
    else:
        accts = (largest or {}).get("value") or []
        if accts and supply_ui:
            top10 = sum(a.get("uiAmount") or 0 for a in accts[:10])
            out["top10_holder_share"] = top10 / supply_ui
            out["largest_account_share"] = (accts[0].get("uiAmount") or 0) / supply_ui
    return out


def fmt_usd(x):
    if x is None:
        return "n/a"
    x = float(x)
    if abs(x) >= 1e9:
        return f"${x/1e9:,.2f}B"
    if abs(x) >= 1e6:
        return f"${x/1e6:,.2f}M"
    if abs(x) >= 1e3:
        return f"${x/1e3:,.1f}K"
    return (f"${x:.8f}".rstrip("0").rstrip(".") if abs(x) < 0.01 else f"${x:,.4f}") if abs(x) < 1 else f"${x:,.2f}"


def risk_flags(m):
    """Deterministic risk heuristics over fetched metrics. Each flag cites its inputs."""
    flags = []
    liq, fdv, vol = m.get("liquidity_usd"), m.get("fdv"), m.get("volume_h24")
    if liq is not None and liq < 50_000:
        flags.append(("HIGH", f"Thin liquidity: top-pair liquidity is {fmt_usd(liq)} (< $50K). "
                               "Exits can move price sharply."))
    if liq and fdv and fdv / liq > 100:
        flags.append(("HIGH", f"FDV/liquidity ratio is {fdv/liq:,.0f}x (FDV {fmt_usd(fdv)} vs "
                               f"liquidity {fmt_usd(liq)}): most supply is not backed by tradable depth."))
    if liq and vol and vol / liq > 5:
        flags.append(("MEDIUM", f"24h volume is {vol/liq:,.1f}x top-pair liquidity — churn is "
                                 "high relative to depth; verify it is not wash activity."))
    age = m.get("pair_age_days")
    if age is not None and 0 <= age < 7:
        flags.append(("MEDIUM", f"Top pair is only {age:.1f} days old — little trading history."))
    tx = m.get("txns_h24") or {}
    buys, sells = tx.get("buys"), tx.get("sells")
    if buys is not None and sells is not None and (buys or sells):
        ratio = buys / max(sells, 1)
        if ratio > 3 or ratio < 0.33:
            flags.append(("MEDIUM", f"24h buy/sell count ratio is {ratio:.2f} ({buys} buys / "
                                     f"{sells} sells) — one-sided flow."))
    top10 = m.get("top10_holder_share")
    if top10 is not None and top10 > 0.5:
        flags.append(("HIGH", f"Top-10 token accounts hold {top10*100:.1f}% of supply — "
                               "concentrated; a single exit can crater price."))
    elif top10 is not None and top10 > 0.3:
        flags.append(("MEDIUM", f"Top-10 token accounts hold {top10*100:.1f}% of supply."))
    chg = m.get("price_change_h24")
    if chg is not None and abs(chg) > 50:
        flags.append(("MEDIUM", f"24h price change is {chg:+.1f}% — extreme move; "
                                 "check for news or manipulation before acting."))
    if not flags:
        flags.append(("LOW", "No heuristic risk flag triggered on fetched metrics. "
                              "This is not a safety guarantee."))
    return flags


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mint", nargs="?", help="Solana token mint address")
    ap.add_argument("--coin", help="CoinGecko coin id (alternative to mint)")
    ap.add_argument("--out", help="write Markdown memo to this path")
    ap.add_argument("--json", dest="json_out", help="write JSON evidence to this path")
    args = ap.parse_args()
    if not args.mint and not args.coin:
        ap.error("give a mint address or --coin <id>")

    fetched_at = datetime.now(timezone.utc).isoformat()
    m = {"mint": args.mint, "coin_id": args.coin, "fetched_at_utc": fetched_at}
    sources = {}

    # --- DexScreener: Solana pairs for the mint ---
    if args.mint:
        try:
            d = fetch_json(f"https://api.dexscreener.com/latest/dex/tokens/{args.mint}")
            pairs = [p for p in (d.get("pairs") or []) if p.get("chainId") == "solana"]
            pairs.sort(key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, reverse=True)
            sources["dexscreener_pairs"] = len(pairs)
            if pairs:
                top = pairs[0]
                base = top.get("baseToken") or {}
                m["symbol"] = base.get("symbol")
                m["name"] = base.get("name")
                m["price_usd"] = float(top["priceUsd"]) if top.get("priceUsd") else None
                m["liquidity_usd"] = (top.get("liquidity") or {}).get("usd")
                m["volume_h24"] = (top.get("volume") or {}).get("h24")
                m["fdv"] = top.get("fdv")
                m["market_cap_dex"] = top.get("marketCap")
                m["txns_h24"] = (top.get("txns") or {}).get("h24")
                m["price_change_h24"] = (top.get("priceChange") or {}).get("h24")
                m["top_pair"] = {"dex": top.get("dexId"), "pair_address": top.get("pairAddress"),
                                 "quote": (top.get("quoteToken") or {}).get("symbol"),
                                 "url": top.get("url")}
                if top.get("pairCreatedAt"):
                    m["pair_age_days"] = (time.time() * 1000 - top["pairCreatedAt"]) / 86_400_000
                m["total_liquidity_usd"] = sum((p.get("liquidity") or {}).get("usd") or 0 for p in pairs)
        except Exception as e:  # degrade, never guess
            sources["dexscreener_error"] = f"{type(e).__name__}: {e}"[:200]

    # --- CoinGecko: resolve coin id from mint, then price + metadata ---
    coin_id = args.coin
    if not coin_id and args.mint:
        try:
            info, src = cg_get(f"/coins/solana/contract/{args.mint}")
            coin_id = info.get("id")
            sources["coingecko_contract_lookup"] = src
            m["categories"] = info.get("categories") or []
            md = info.get("market_data") or {}
            m["cg_market_cap"] = (md.get("market_cap") or {}).get("usd")
            m["cg_total_volume"] = (md.get("total_volume") or {}).get("usd")
            m["cg_price_change_7d"] = md.get("price_change_percentage_7d")
            m["cg_price_change_30d"] = md.get("price_change_percentage_30d")
            m["homepage"] = ((info.get("links") or {}).get("homepage") or [None])[0]
        except Exception as e:
            sources["coingecko_contract_error"] = f"{type(e).__name__}: {e}"[:200]
    if coin_id:
        m["coin_id"] = coin_id
        try:
            px, src = cg_get(f"/simple/price?ids={coin_id}&vs_currencies=usd"
                             "&include_market_cap=true&include_24hr_change=true")
            row = px.get(coin_id) or {}
            m["cg_price_usd"] = row.get("usd")
            m["cg_market_cap"] = m.get("cg_market_cap") or row.get("usd_market_cap")
            m["cg_change_24h"] = row.get("usd_24h_change")
            sources["coingecko_price"] = src
        except Exception as e:
            sources["coingecko_price_error"] = f"{type(e).__name__}: {e}"[:200]
        # same-category comparables (first category only, top by market cap)
        try:
            info, _ = cg_get(f"/coins/{coin_id}?localization=false&tickers=false"
                             "&community_data=false&developer_data=false")
            cats = info.get("categories") or m.get("categories") or []
            m["categories"] = cats
            if cats:
                cat_list, _ = cg_get("/coins/categories/list")
                name2id = {c.get("name"): c.get("category_id") for c in cat_list}
                specific = [c for c in cats if not c.endswith("Ecosystem") and "Index" not in c]
                pref = (specific[0] if specific else cats[0])
                cat_id = name2id.get(pref) or pref.lower().replace(" ", "-")
                comp, _ = cg_get(f"/coins/markets?vs_currency=usd&category={cat_id}"
                                 "&order=market_cap_desc&per_page=5&page=1")
                m["comparables"] = [{"id": c.get("id"), "symbol": (c.get("symbol") or "").upper(),
                                     "market_cap": c.get("market_cap"),
                                     "change_24h": c.get("price_change_percentage_24h")}
                                    for c in comp if c.get("id") != coin_id][:4]
        except Exception as e:
            sources["coingecko_comparables_error"] = f"{type(e).__name__}: {e}"[:200]

    # --- CoinGecko onchain (Analyst): token + pools, covers unlisted long tail ---
    if args.mint:
        try:
            oc, src = cg_get(f"/onchain/networks/solana/tokens/{args.mint}")
            at = ((oc.get("data") or {}).get("attributes")) or {}
            m["oc_price_usd"] = float(at["price_usd"]) if at.get("price_usd") else None
            m["oc_fdv_usd"] = float(at["fdv_usd"]) if at.get("fdv_usd") else None
            m["oc_market_cap_usd"] = float(at["market_cap_usd"]) if at.get("market_cap_usd") else None
            m["oc_total_reserve_usd"] = float(at["total_reserve_in_usd"]) if at.get("total_reserve_in_usd") else None
            vol = at.get("volume_usd") or {}
            m["oc_volume_h24"] = float(vol["h24"]) if vol.get("h24") else None
            pools, _ = cg_get(f"/onchain/networks/solana/tokens/{args.mint}/pools?page=1")
            plist = pools.get("data") or []
            m["oc_pools_page1"] = len(plist)
            sources["coingecko_onchain"] = src
        except Exception as e:
            sources["coingecko_onchain_error"] = f"{type(e).__name__}: {e}"[:200]

    # --- Solana RPC: supply + holder concentration ---
    # Called individually (not batched): public mainnet rate-limits
    # getTokenLargestAccounts per method, and a batch attempt would burn
    # that budget before the spaced retry. The largest-accounts call goes
    # last, after a pause, so it meets a fresher rate window.
    if args.mint:
        supply = largest = None
        try:
            supply = solana_rpc("getTokenSupply", [args.mint])
        except Exception as e:
            sources["solana_rpc_supply_error"] = f"{type(e).__name__}: {e}"[:200]
        time.sleep(15)
        try:
            largest = solana_rpc("getTokenLargestAccounts", [args.mint])
        except Exception as e:
            sources["solana_rpc_largest_error"] = f"{type(e).__name__}: {e}"[:200]
            # Fallback: read token-account amounts directly via
            # getProgramAccounts (dataSlice = amount field only) and compute
            # concentration ourselves. Feasible for long-tail mints with a
            # modest holder count; heavy mints fail honestly into the memo.
            try:
                largest = largest_via_program_accounts(args.mint)
                sources["solana_rpc_largest_fallback"] = "getProgramAccounts amounts"
            except Exception as e2:
                sources["solana_rpc_largest_fallback_error"] = f"{type(e2).__name__}: {e2}"[:200]
        if supply is not None or largest is not None:
            m.update(holder_concentration(supply, largest))
            sources["solana_rpc"] = SOLANA_RPC

    m["sources"] = sources
    flags = risk_flags(m)
    m["risk_flags"] = [{"level": lvl, "note": note} for lvl, note in flags]

    # --- memo ---
    title = m.get("symbol") or coin_id or args.mint
    L = [f"# Token due-diligence memo: {title}", "",
         f"- Fetched (UTC): {fetched_at}",
         f"- Mint: `{args.mint}`" if args.mint else f"- CoinGecko id: `{coin_id}`",
         f"- CoinGecko id: `{coin_id}`" if coin_id else "- CoinGecko id: not resolved",
         "", "## Market snapshot (every figure sourced below)", ""]
    rows = [
        ("Price (DexScreener top pair)", fmt_usd(m.get("price_usd"))),
        ("Price (CoinGecko)", fmt_usd(m.get("cg_price_usd"))),
        ("Market cap (CoinGecko)", fmt_usd(m.get("cg_market_cap"))),
        ("FDV (DexScreener)", fmt_usd(m.get("fdv"))),
        ("Top-pair liquidity", fmt_usd(m.get("liquidity_usd"))),
        ("Total Solana liquidity (all pairs)", fmt_usd(m.get("total_liquidity_usd"))),
        ("24h volume (top pair)", fmt_usd(m.get("volume_h24"))),
        ("24h change (CoinGecko)", f"{m['cg_change_24h']:+.2f}%" if m.get("cg_change_24h") is not None else "n/a"),
        ("7d / 30d change (CoinGecko)", f"{m.get('cg_price_change_7d'):+.1f}% / {m.get('cg_price_change_30d'):+.1f}%"
         if m.get("cg_price_change_7d") is not None and m.get("cg_price_change_30d") is not None else "n/a"),
        ("Top pair age", f"{m['pair_age_days']:.1f} days" if m.get("pair_age_days") is not None else "n/a"),
        ("Supply (Solana RPC)", f"{m['supply_ui']:,.0f}" if m.get("supply_ui") else "n/a"),
        ("Top-10 holder share", f"{m['top10_holder_share']*100:.1f}%" if m.get("top10_holder_share") is not None else "n/a"),
        ("Token accounts (holders)", f"{m['holders_total']:,}" if m.get("holders_total") else "n/a"),
    ]
    for k, v in rows:
        L.append(f"- {k}: {v}")
    if m.get("top_pair"):
        tp = m["top_pair"]
        L += ["", f"Top pair: {tp['dex']} vs {tp['quote']} — {tp['url']}"]
    if m.get("categories"):
        L += ["", f"Categories (CoinGecko): {', '.join(m['categories'])}"]
    if m.get("oc_price_usd") is not None or m.get("oc_total_reserve_usd") is not None:
        L += ["", "## Onchain view (CoinGecko onchain / GeckoTerminal)", ""]
        L.append(f"- Onchain price: {fmt_usd(m.get('oc_price_usd'))}")
        L.append(f"- Onchain FDV: {fmt_usd(m.get('oc_fdv_usd'))}")
        L.append(f"- Total reserve across pools: {fmt_usd(m.get('oc_total_reserve_usd'))}")
        L.append(f"- Onchain 24h volume: {fmt_usd(m.get('oc_volume_h24'))}")
        L.append(f"- Pools (first page): {m.get('oc_pools_page1', 'n/a')}")
    if m.get("comparables"):
        L += ["", "## Same-category comparables (CoinGecko, by market cap)", ""]
        for c in m["comparables"]:
            chg = f"{c['change_24h']:+.1f}%" if c.get("change_24h") is not None else "n/a"
            L.append(f"- {c['symbol']} ({c['id']}): mcap {fmt_usd(c.get('market_cap'))}, 24h {chg}")
    L += ["", "## Risk flags (deterministic heuristics over the fetched data)", ""]
    for lvl, note in flags:
        L.append(f"- [{lvl}] {note}")
    L += ["", "## Sources", ""]
    for k, v in sources.items():
        L.append(f"- {k}: {v}")
    L += ["", "_Generated by the Solana Token Due-Diligence Agent. "
              "Market data by [CoinGecko](https://www.coingecko.com). "
              "Figures are point-in-time API responses; verify before acting. Not financial advice._", ""]
    memo = "\n".join(L)

    if args.out:
        with open(args.out, "w") as f:
            f.write(memo)
    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(m, f, indent=2)
    print(memo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
