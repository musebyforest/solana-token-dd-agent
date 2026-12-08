# Audit: solana_dd.py — risk scoring & data handling

Scope: `solana_dd.py` (single-file Solana token due-diligence agent). Focus:
`risk_flags()`, `holder_concentration()` (extracted from `main()`),
`solana_rpc*()` helpers, and the DexScreener/CoinGecko data plumbing.

## Bugs found

| # | Severity | Location | Bug |
|---|----------|----------|-----|
| 1 | Medium | `risk_flags`, txns block (~line 219) | `if buys is not None and sells:` treats `sells == 0` as missing, so the `max(sells, 1)` guard was dead code and a buys-only hour (or sells-only with `buys=0`) never raised the one-sided-flow flag. Fixed. |
| 2 | Medium | holder math in `main()` (~old line 382) | `int(supply_raw)` where `supply_raw == "0"` is truthy → `total_raw = 0` → `ZeroDivisionError` crashed the whole run on zero-supply mints. Fixed via `total_raw > 0` guard inside the extracted `holder_concentration()`. |
| 3 | Low | `risk_flags`, pair age (~line 215) | `pair_age_days` can be negative (future `pairCreatedAt` / clock skew) and still satisfy `age < 7`, producing a bogus "only -3.2 days old" flag. Fixed with `0 <= age < 7`. |
| 4 | Low | `risk_flags`, txns block | `buys=0, sells=0` produced ratio `0.0 < 0.33` → false "one-sided flow" flag once bug #1's guard was corrected. Fixed by requiring `buys or sells` before computing the ratio. |
| 5 | Low | `main()` supply parsing (old ~line 376) | Fallback `(supply or {}).get("uiAmount")` reads a key `getTokenSupply` never returns at top level; `value.uiAmountString` (always present) is ignored, so `supply_ui` can be `None` even when supply data exists. Not fixed — changing the supply source affects downstream math; noted for follow-up. |
| 6 | Low | `holders_total` | Counts token *accounts* (or decoded program accounts), not unique holder wallets — one wallet can own many token accounts. Documented limitation; flag text already says "token accounts". |
| 7 | Low | comparables fetch (~line 327) | Fetches `per_page=5` then `[:4]` after excluding the coin itself; when the coin is not in the top 5, a valid comparable is dropped. Borderline intent; left as-is. |
| 8 | Info | `solana_rpc_batch` (~line 72) | Dead code — `main()` deliberately uses `solana_rpc()` per-call for rate-limit reasons. `raise last` would also `raise None` if `SOLANA_RPCS` were ever empty (it cannot be via env). Left as-is. |
| 9 | Info | `largest_via_program_accounts` | Returns `holders_total = len(amounts)` which excludes accounts whose `dataSlice` decode isn't exactly 8 bytes; also counts accounts, not holders (see #6). Acceptable for a fallback path. |

## Fixes applied

1. **`risk_flags` buy/sell guard** — `and sells` → `and sells is not None and (buys or sells)` so `sells == 0` is handled by `max(sells, 1)` and the 0/0 case stays silent.
2. **Holder-concentration extraction + zero-supply guard** — the inline block in `main()` was moved into `holder_concentration(supply, largest)` (same semantics, returns a dict `m.update()`d), with `total_raw > 0` checked before dividing. This also makes the math unit-testable.
3. **Negative pair age** — flag now requires `0 <= age < 7`.

## Tests

`tests/test_risk_and_holders.py` — 26 tests, all passing
(`python3 -m unittest discover -s tests`). Covers: every `risk_flags`
heuristic and its boundaries (liq = $50K, FDV/liq = 100x implied, age = 7d,
|chg| = 50%, top10 = 0.3/0.5), empty/zero/missing metric dicts, sells=0 and
0/0 txn edge cases, negative pair age; `holder_concentration` with empty
holder lists, a single holder, >10 accounts (top-10 slice correctness),
missing supply / missing largest-accounts / both missing, zero raw supply,
the `getProgramAccounts` raw-amount fallback path, and null `uiAmount`s;
plus `solana_rpc_batch` result-by-id mapping, missing ids, and RPC error
propagation (mocked `fetch_json`).
