#!/usr/bin/env python3
"""Unit tests for solana_dd risk_flags and holder_concentration.

Run: python3 -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import solana_dd


def levels(flags):
    return [lvl for lvl, _ in flags]


class TestRiskFlags(unittest.TestCase):
    def test_empty_metrics_low(self):
        flags = solana_dd.risk_flags({})
        self.assertEqual(flags, [("LOW", flags[0][1])])
        self.assertEqual(levels(flags), ["LOW"])

    def test_thin_liquidity(self):
        flags = solana_dd.risk_flags({"liquidity_usd": 10_000})
        self.assertIn("HIGH", levels(flags))
        self.assertTrue(any("Thin liquidity" in n for _, n in flags))

    def test_liquidity_boundary_not_flagged(self):
        flags = solana_dd.risk_flags({"liquidity_usd": 50_000})
        self.assertFalse(any("Thin liquidity" in n for _, n in flags))

    def test_fdv_liquidity_ratio(self):
        flags = solana_dd.risk_flags({"liquidity_usd": 10_000, "fdv": 2_000_000})
        self.assertTrue(any("FDV/liquidity" in n for _, n in flags))

    def test_zero_liquidity_no_division_error(self):
        # liq == 0 must flag thin liquidity but not crash on fdv/liq or vol/liq
        flags = solana_dd.risk_flags({"liquidity_usd": 0, "fdv": 1e9,
                                      "volume_h24": 1e9})
        self.assertIn("HIGH", levels(flags))
        self.assertFalse(any("FDV/liquidity" in n for _, n in flags))
        self.assertFalse(any("volume is" in n for _, n in flags))

    def test_volume_to_liquidity(self):
        flags = solana_dd.risk_flags({"liquidity_usd": 10_000,
                                      "volume_h24": 60_000})
        self.assertTrue(any("churn" in n or "wash" in n for _, n in flags))

    def test_pair_age(self):
        flags = solana_dd.risk_flags({"pair_age_days": 3.5})
        self.assertTrue(any("days old" in n for _, n in flags))
        flags = solana_dd.risk_flags({"pair_age_days": 30})
        self.assertFalse(any("days old" in n for _, n in flags))

    def test_negative_pair_age_not_flagged(self):
        # future pairCreatedAt / clock skew must not produce "only -X days old"
        flags = solana_dd.risk_flags({"pair_age_days": -2.0})
        self.assertFalse(any("days old" in n for _, n in flags))

    def test_buy_sell_ratio(self):
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 100, "sells": 10}})
        self.assertTrue(any("buy/sell" in n for _, n in flags))
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 10, "sells": 100}})
        self.assertTrue(any("buy/sell" in n for _, n in flags))
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 50, "sells": 50}})
        self.assertFalse(any("buy/sell" in n for _, n in flags))

    def test_buy_sell_zero_sells_flagged(self):
        # sells == 0 used to be skipped by the falsy `and sells` check
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 10, "sells": 0}})
        self.assertTrue(any("buy/sell" in n for _, n in flags))

    def test_buy_sell_both_zero_not_flagged(self):
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 0, "sells": 0}})
        self.assertFalse(any("buy/sell" in n for _, n in flags))

    def test_buy_sell_missing_keys_not_flagged(self):
        flags = solana_dd.risk_flags({"txns_h24": {"buys": 10}})
        self.assertFalse(any("buy/sell" in n for _, n in flags))
        flags = solana_dd.risk_flags({"txns_h24": None})
        self.assertFalse(any("buy/sell" in n for _, n in flags))

    def test_top10_concentration_thresholds(self):
        flags = solana_dd.risk_flags({"top10_holder_share": 0.6})
        self.assertIn("HIGH", levels(flags))
        self.assertTrue(any("Top-10" in n for _, n in flags))
        flags = solana_dd.risk_flags({"top10_holder_share": 0.4})
        self.assertIn("MEDIUM", levels(flags))
        self.assertNotIn("HIGH", levels(flags))
        flags = solana_dd.risk_flags({"top10_holder_share": 0.2})
        self.assertFalse(any("Top-10" in n for _, n in flags))

    def test_price_change_extreme(self):
        flags = solana_dd.risk_flags({"price_change_h24": 60})
        self.assertTrue(any("price change" in n for _, n in flags))
        flags = solana_dd.risk_flags({"price_change_h24": -60})
        self.assertTrue(any("price change" in n for _, n in flags))
        flags = solana_dd.risk_flags({"price_change_h24": 50})
        self.assertFalse(any("price change" in n for _, n in flags))


class TestHolderConcentration(unittest.TestCase):
    def supply(self, ui=1000.0, raw="1000000000"):
        return {"context": {}, "value": {"amount": raw, "decimals": 6,
                                         "uiAmount": ui,
                                         "uiAmountString": str(ui)}}

    def test_empty_holder_list(self):
        out = solana_dd.holder_concentration(self.supply(), {"value": []})
        self.assertEqual(out.get("supply_ui"), 1000.0)
        self.assertNotIn("top10_holder_share", out)
        self.assertNotIn("largest_account_share", out)

    def test_single_holder(self):
        out = solana_dd.holder_concentration(
            self.supply(), {"value": [{"uiAmount": 1000.0}]})
        self.assertAlmostEqual(out["top10_holder_share"], 1.0)
        self.assertAlmostEqual(out["largest_account_share"], 1.0)

    def test_top10_sums_only_first_ten(self):
        accts = [{"uiAmount": 100.0}] * 15  # 15 accounts x 100 = 1500 > supply
        out = solana_dd.holder_concentration(self.supply(ui=2000.0),
                                             {"value": accts})
        # top-10 of 15 equal accounts = 1000 / 2000 = 0.5, not 0.75
        self.assertAlmostEqual(out["top10_holder_share"], 0.5)
        self.assertAlmostEqual(out["largest_account_share"], 0.05)

    def test_missing_supply(self):
        out = solana_dd.holder_concentration(
            None, {"value": [{"uiAmount": 5.0}]})
        self.assertNotIn("top10_holder_share", out)
        self.assertNotIn("supply_ui", out)

    def test_missing_largest(self):
        out = solana_dd.holder_concentration(self.supply(), None)
        self.assertEqual(out.get("supply_ui"), 1000.0)
        self.assertNotIn("top10_holder_share", out)

    def test_both_missing(self):
        self.assertEqual(solana_dd.holder_concentration(None, None), {})

    def test_zero_raw_supply_no_crash(self):
        # supply_raw == "0" is truthy; must not ZeroDivisionError
        out = solana_dd.holder_concentration(
            self.supply(raw="0"),
            {"amounts_raw_top": [5, 3], "holders_total": 2})
        self.assertNotIn("top10_holder_share", out)

    def test_program_accounts_fallback_raw_path(self):
        out = solana_dd.holder_concentration(
            self.supply(ui=1000.0, raw="1000000"),
            {"amounts_raw_top": [400_000, 100_000], "holders_total": 42})
        self.assertAlmostEqual(out["top10_holder_share"], 0.5)
        self.assertAlmostEqual(out["largest_account_share"], 0.4)
        self.assertEqual(out["holders_total"], 42)

    def test_null_ui_amounts_treated_as_zero(self):
        out = solana_dd.holder_concentration(
            self.supply(ui=100.0),
            {"value": [{"uiAmount": None}, {"uiAmount": 50.0}]})
        self.assertAlmostEqual(out["top10_holder_share"], 0.5)


class TestSolanaRpcBatch(unittest.TestCase):
    def test_error_response_raises(self):
        fake = [{"jsonrpc": "2.0", "id": 1, "error": {"code": -32602,
                                                    "message": "Invalid param"}}]
        with mock.patch.object(solana_dd, "fetch_json", return_value=fake):
            with self.assertRaises(RuntimeError):
                solana_dd.solana_rpc_batch([("getTokenSupply", ["mint"])])

    def test_results_mapped_by_id(self):
        fake = [{"jsonrpc": "2.0", "id": 2, "result": "b"},
                {"jsonrpc": "2.0", "id": 1, "result": "a"}]
        with mock.patch.object(solana_dd, "fetch_json", return_value=fake):
            out = solana_dd.solana_rpc_batch([("m1", []), ("m2", [])])
        self.assertEqual(out, ["a", "b"])

    def test_missing_id_treated_as_none_result(self):
        fake = [{"jsonrpc": "2.0", "id": 1, "result": "a"}]
        with mock.patch.object(solana_dd, "fetch_json", return_value=fake):
            out = solana_dd.solana_rpc_batch([("m1", []), ("m2", [])])
        self.assertEqual(out, ["a", None])


if __name__ == "__main__":
    unittest.main()
