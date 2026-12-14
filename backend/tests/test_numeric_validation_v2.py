"""Focused regression tests for numeric normalization and validation integrity.

Covers:
1. Tier-1 / Tier 1 / Tier-2 / Tier 3 categorical labels.
2. Tier labels alongside genuine quantitative claims (valid and invalid).
3. $34.29B against exact underlying evidence (Dec 14 Daily Brief fixture).
4. $9.38M against exact underlying evidence (Dec 13 Daily Brief / Emerging Tokens fixture).
5. K / M / B / T abbreviation normalization and strict half-ULP boundary rejection.
6. Negative and signed financial values (and sign-mismatch rejection).
7. Percentage vs. ratio equivalence for allowlisted share fields (50.31% <-> 0.5031).
8. Incorrect percentage claims that must still fail.
9. Percentage-point / non-share ratio distinctions (no arbitrary x100 matching).
10. Unsupported financial values that must still fail.
11. Decimal precision preservation (no float conversion).
12. Existing validation and withholding lifecycle behavior.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest

from backend.reporting.schemas import (
    EvidenceItem,
    EvidencePackage,
    GeneratedReportContent,
    ReportValidationError,
    allowed_numeric_fields_for_snapshot,
    extract_statement_number_tokens,
    extract_statement_numbers,
    validate_report_against_evidence,
)

T0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)


def _make_package(items: tuple[EvidenceItem, ...]) -> EvidencePackage:
    return EvidencePackage(
        scope="ecosystem",
        as_of=T0,
        subject_label="Solana Ecosystem",
        asset_id=None,
        pool_id=None,
        items=items,
        data_gaps=(),
        report_freshness="current",
        latest_evidence_at=T0,
        earliest_evidence_at=T0 - timedelta(minutes=5),
        report_type="daily_brief",
    )


def _make_report(
    *,
    statement: str,
    evidence_ids: list[str],
    numeric_claims: list[dict],
) -> GeneratedReportContent:
    return GeneratedReportContent.model_validate(
        {
            "title": "Solana Ecosystem Validation Regression Fixture",
            "scope": "ecosystem",
            "report_freshness": "current",
            "generated_at": (T0 + timedelta(seconds=30)).isoformat(),
            "as_of": T0.isoformat(),
            "executive_summary": "Deterministic evidence-backed regression fixture summary.",
            "market_conditions": "Observed market conditions matched persisted snapshots.",
            "key_observations": [
                {
                    "statement": statement,
                    "classification": "fact",
                    "evidence_ids": evidence_ids,
                    "numeric_claims": numeric_claims,
                }
            ],
            "positive_developments": [],
            "risk_factors": [],
            "intelligence_events": [],
            "limitations": ["Bounded monitored pool coverage."],
            "confidence": "medium",
            "evidence_references": evidence_ids,
        }
    )


def _ev(ev_id: str, ev_type: str, snapshot: dict) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=ev_id,
        evidence_type=ev_type,
        source="test",
        record_id=ev_id,
        observed_at=T0,
        ingested_at=T0,
        ingestion_run_id=None,
        raw_api_response_id=1,
        source_url=None,
        snapshot=snapshot,
    )


# ---------------------------------------------------------------------------
# 1 & 2. Tier-1 / Tier 1 categorical labels & quantitative claims alongside them
# ---------------------------------------------------------------------------


def test_tier_labels_ignored_while_preserving_quantitative_extraction() -> None:
    assert extract_statement_numbers("Tier-1, Tier 1, Tier-2, Tier 2, Tier-3, and tier 3 pools were observed.") == []

    # Real Dec 14 withheld liquidity_watch statement
    nums = extract_statement_numbers(
        "The monitored Tier 1 Raydium SOL / USDC pool demonstrated resilient depth with $9,325,679.70 USD in total pool liquidity."
    )
    assert nums == [Decimal("9325679.70")]

    # Real Dec 14 withheld market_update_6h statement
    pkg = _make_package(
        (
            _ev(
                "EV-001",
                "pool_snapshot",
                {
                    "buys_24h": 16961,
                    "sells_24h": 15926,
                    "pool_liquidity_usd": "9325679.6975",
                },
            ),
        )
    )
    valid_report = _make_report(
        statement=(
            "Onchain trading in the Tier-1 Raydium SOL/USDC pool showed positive transaction flow "
            "balance over the 24-hour period, logging 16,961 buy orders against 15,926 sell orders."
        ),
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "buys", "value": "16961", "unit": "count", "evidence_id": "EV-001", "evidence_field": "buys_24h"},
            {"metric": "sells", "value": "15926", "unit": "count", "evidence_id": "EV-001", "evidence_field": "sells_24h"},
        ],
    )
    assert validate_report_against_evidence(valid_report, pkg) == ["EV-001"]

    # Tier label MUST NOT mask a fabricated quantitative value in the same sentence
    bad_report = _make_report(
        statement="The Tier-1 Raydium SOL/USDC pool logged 99,999 buy orders against 15,926 sell orders.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "buys", "value": "16961", "unit": "count", "evidence_id": "EV-001", "evidence_field": "buys_24h"},
            {"metric": "sells", "value": "15926", "unit": "count", "evidence_id": "EV-001", "evidence_field": "sells_24h"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(bad_report, pkg)


# ---------------------------------------------------------------------------
# 3, 4, 5. Abbreviated financial values ($34.29B, $9.38M, K/M/B/T)
# ---------------------------------------------------------------------------


def test_abbreviated_financial_values_dec14_daily_brief_and_dec13_pool_fixtures() -> None:
    # Exact Decimal extraction without float conversion
    tokens = extract_statement_number_tokens(
        "Market cap $34.29B, liquidity $9.38M, volume $125.4K, and global benchmark $1.25T."
    )
    assert [(t.value, t.abbreviation, t.scale, t.display_decimal_places) for t in tokens] == [
        (Decimal("34290000000.00"), "B", Decimal("1000000000"), 2),
        (Decimal("9380000.00"), "M", Decimal("1000000"), 2),
        (Decimal("125400.0"), "K", Decimal("1000"), 1),
        (Decimal("1250000000000.00"), "T", Decimal("1000000000000"), 2),
    ]
    assert all(isinstance(t.value, Decimal) for t in tokens)

    # Real Dec 14 Daily Brief fixture ($34.29B and $1.64B)
    pkg_daily = _make_package(
        (
            _ev(
                "EV-001",
                "token_market_snapshot",
                {
                    "aggregated_price_usd": "57.7",
                    "price_change_24h_pct": "-0.81951",
                    "aggregated_market_cap_usd": "34294259317",
                    "aggregated_volume_24h_usd": "1644502113",
                },
            ),
            _ev(
                "EV-002",
                "pool_snapshot",
                {
                    "pool_liquidity_usd": "9380957.6153",
                    "pool_volume_1h_usd": "125432.10",
                },
            ),
        )
    )
    valid_daily = _make_report(
        statement=(
            "CoinGecko aggregated market data recorded SOL at $57.70 with a 24-hour price change "
            "of -0.82%, supported by an aggregated market capitalization of $34.29B and 24-hour "
            "aggregated trading volume of $1.64B."
        ),
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "price", "value": "57.7", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd", "display_precision": 2},
            {"metric": "chg", "value": "-0.82", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct", "display_precision": 2},
            {"metric": "mcap", "value": "34294259317", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_market_cap_usd"},
            {"metric": "vol", "value": "1644502113", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_volume_24h_usd"},
        ],
    )
    assert validate_report_against_evidence(valid_daily, pkg_daily) == ["EV-001"]

    # Real Dec 13 Daily Brief / Emerging Tokens fixture ($9.38M & $125.4K)
    valid_pool = _make_report(
        statement="Pool depth remained resilient at $9.38M with 1-hour volume of $125.4K.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {"metric": "liq", "value": "9380957.6153", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd"},
            {"metric": "vol1h", "value": "125432.10", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_volume_1h_usd"},
        ],
    )
    assert validate_report_against_evidence(valid_pool, pkg_daily) == ["EV-002"]

    # Misrounded abbreviation ($9.37M vs 9,380,957.6153 -> diff 10,957.62 > 5,000 half-ULP) MUST FAIL
    bad_abbrev = _make_report(
        statement="Pool depth remained resilient at $9.37M.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {"metric": "liq", "value": "9380957.6153", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(bad_abbrev, pkg_daily)

    # Misrounded $34.30B vs 34,294,259,317 (diff 5,740,683 > 5,000,000 half-ULP) MUST FAIL
    bad_billion = _make_report(
        statement="SOL aggregated market capitalization reached $34.30B.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "mcap", "value": "34294259317", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_market_cap_usd"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(bad_billion, pkg_daily)


# ---------------------------------------------------------------------------
# 6. Negative and signed financial values
# ---------------------------------------------------------------------------


def test_signed_financial_values_and_sign_mismatch_rejection() -> None:
    pkg = _make_package(
        (
            _ev(
                "EV-001",
                "intelligence_event",
                {
                    "abs_change_usd": "-1250400.50",
                    "price_change_24h_pct": "-4.25",
                },
            ),
        )
    )

    valid_signed = _make_report(
        statement="Pool liquidity shifted by -$1.25M alongside a -4.25% 24-hour move.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "delta", "value": "-1250400.50", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "abs_change_usd"},
            {"metric": "pct", "value": "-4.25", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct"},
        ],
    )
    assert validate_report_against_evidence(valid_signed, pkg) == ["EV-001"]

    # Explicit opposite sign (+$1.25M when evidence is -$1.25M) MUST FAIL
    wrong_sign = _make_report(
        statement="Pool liquidity shifted by +$1.25M alongside a -4.25% 24-hour move.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "delta", "value": "-1250400.50", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "abs_change_usd"},
            {"metric": "pct", "value": "-4.25", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(wrong_sign, pkg)


# ---------------------------------------------------------------------------
# 7, 8, 9. Percentage vs ratio equivalence & percentage-point distinctions
# ---------------------------------------------------------------------------


def test_percentage_ratio_equivalence_and_strict_boundaries() -> None:
    # Real Dec 14 withheld onchain_activity fixture: buy_transaction_share = 0.5031 <-> 50.31%
    pkg = _make_package(
        (
            _ev(
                "EV-001",
                "onchain_activity_snapshot",
                {
                    "total_volume_24h_usd": "1921159.53",
                    "total_txns_24h_count": 40090,
                    "buys_24h_count": 20171,
                    "sells_24h_count": 19919,
                    "buy_transaction_share": "0.5031",
                },
            ),
            _ev(
                "EV-002",
                "intelligence_event",
                {
                    "spike_ratio": "0.50",
                    "score_change_24h": "5.0",
                },
            ),
        )
    )

    valid_share = _make_report(
        statement=(
            "Monitored DEX activity recorded 24-hour trading volume of $1,921,159.53 across "
            "40,090 transactions, with 20,171 buy transactions and 19,919 sell transactions "
            "yielding a buy transaction share of 50.31%."
        ),
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "vol", "value": "1921159.53", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "total_volume_24h_usd"},
            {"metric": "txns", "value": "40090", "unit": "count", "evidence_id": "EV-001", "evidence_field": "total_txns_24h_count"},
            {"metric": "buys", "value": "20171", "unit": "count", "evidence_id": "EV-001", "evidence_field": "buys_24h_count"},
            {"metric": "sells", "value": "19919", "unit": "count", "evidence_id": "EV-001", "evidence_field": "sells_24h_count"},
            {"metric": "share", "value": "0.5031", "unit": "ratio", "evidence_id": "EV-001", "evidence_field": "buy_transaction_share"},
        ],
    )
    assert validate_report_against_evidence(valid_share, pkg) == ["EV-001"]

    # Incorrect percentage for share (50.35% vs 0.5031) MUST FAIL
    wrong_pct = _make_report(
        statement="Buy transactions represented a 50.35% share of observed DEX trades.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "share", "value": "0.5031", "unit": "ratio", "evidence_id": "EV-001", "evidence_field": "buy_transaction_share"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(wrong_pct, pkg)

    # Plain number 50.31 WITHOUT '%' MUST NOT match ratio 0.5031
    missing_pct_sign = _make_report(
        statement="Buy transactions recorded a score of 50.31 across observed DEX trades.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "share", "value": "0.5031", "unit": "ratio", "evidence_id": "EV-001", "evidence_field": "buy_transaction_share"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(missing_pct_sign, pkg)

    # Non-share ratio (spike_ratio=0.50) MUST NOT match "50%" via x100 equivalence
    non_share_ratio = _make_report(
        statement="Observed volume spike ratio reached 50%.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {"metric": "spike", "value": "0.50", "unit": "ratio", "evidence_id": "EV-002", "evidence_field": "spike_ratio"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(non_share_ratio, pkg)

    # Score point delta (score_change_24h=5.0) MUST NOT match "5%" or "500%"
    score_delta_as_pct = _make_report(
        statement="Sentiment score shifted by 5.0% over 24 hours.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {"metric": "delta", "value": "5.0", "unit": "ratio", "evidence_id": "EV-002", "evidence_field": "score_change_24h"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(score_delta_as_pct, pkg)


# ---------------------------------------------------------------------------
# 10 & 11. Unsupported financial values & unit separation
# ---------------------------------------------------------------------------


def test_unsupported_financial_values_and_currency_unit_isolation_still_fail() -> None:
    pkg = _make_package(
        (
            _ev(
                "EV-001",
                "pool_snapshot",
                {
                    "pool_liquidity_usd": "9380957.6153",
                    "buys_24h": 17859,
                },
            ),
        )
    )

    # Currency-marked prose value cannot match a count claim even if numerically identical
    currency_vs_count = _make_report(
        statement="Pool recorded $17,859 in liquidity.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "buys", "value": "17859", "unit": "count", "evidence_id": "EV-001", "evidence_field": "buys_24h"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(currency_vs_count, pkg)

    # Extra unsupported abbreviated value in prose MUST FAIL
    extra_unbacked = _make_report(
        statement="Pool liquidity stood at $9.38M while unverified side liquidity was $2.50M.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "liq", "value": "9380957.6153", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "pool_liquidity_usd"},
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(extra_unbacked, pkg)


# ---------------------------------------------------------------------------
# 12. Canonical evidence-field contract, dotted-path rejection & precision
# ---------------------------------------------------------------------------


def test_canonical_evidence_field_contract_and_dotted_path_rejection() -> None:
    dislocation_ev = _ev(
        "EV-001",
        "intelligence_event",
        {
            "event_type": "price_dislocation",
            "pool_price_usd": "59.2158267699592",
            "aggregated_market_price_usd": "57.94",
            "pct_diff": "2.201979",
            "timestamp_skew_seconds": 307,
        },
    )
    onchain_ev = _ev(
        "EV-002",
        "onchain_activity_snapshot",
        {
            "activity_scope": "dex_aggregate",
            "buy_volume_usd": "981234.50",
            "sell_volume_usd": "939925.03",
            "total_volume_usd": "1921159.53",
            "buy_count": 20171,
            "sell_count": 19919,
            "metrics_json": {
                "observed_pool_trades": {"window_24h": {"buy_volume_usd": "981234.50"}},
                "token_holders_and_supply": {
                    "by_subject_type": {"provider_unclassified": {"top_10_pct_by_symbol": {"SOL": "59.50"}}}
                },
            },
        },
    )
    report_ev = _ev(
        "EV-003",
        "ai_report",
        {
            "slug": "market-movers-2026-12-14-1200utc",
            "executive_summary": "SOL moved to $57.70.",
        },
    )

    # Prompt serialization exposes exact permitted top-level fields and empty map for text-only items
    assert dislocation_ev.to_prompt_dict()["allowed_numeric_fields"] == {
        "aggregated_market_price_usd": "usd",
        "pct_diff": "percent",
        "pool_price_usd": "usd",
        "timestamp_skew_seconds": "count",
    }
    assert allowed_numeric_fields_for_snapshot(onchain_ev.snapshot) == {
        "buy_count": "count",
        "buy_volume_usd": "usd",
        "sell_count": "count",
        "sell_volume_usd": "usd",
        "total_volume_usd": "usd",
    }
    assert report_ev.to_prompt_dict()["allowed_numeric_fields"] == {}

    pkg = _make_package((dislocation_ev, onchain_ev, report_ev))

    # Canonical flattened fields PASS
    valid = _make_report(
        statement=(
            "A price dislocation was observed with pool price $59.22 versus aggregated market price "
            "$57.94 (+2.20%, skew 307 seconds), while observed buy volume reached $981,234.50."
        ),
        evidence_ids=["EV-001", "EV-002"],
        numeric_claims=[
            {"metric": "pool_px", "value": "59.2158267699592", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "pool_price_usd", "display_precision": 2},
            {"metric": "mkt_px", "value": "57.94", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_market_price_usd", "display_precision": 2},
            {"metric": "diff", "value": "2.201979", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "pct_diff", "display_precision": 2},
            {"metric": "skew", "value": "307", "unit": "count", "evidence_id": "EV-001", "evidence_field": "timestamp_skew_seconds", "display_precision": 0},
            {"metric": "buy_vol", "value": "981234.50", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "buy_volume_usd", "display_precision": 2},
        ],
    )
    assert validate_report_against_evidence(valid, pkg) == ["EV-001", "EV-002"]

    # Arbitrary nested dotted paths and prose fields MUST BE REJECTED
    for bad_field, ev_id, val, unit in (
        ("data.pool_price_usd", "EV-001", "59.2158267699592", "usd"),
        ("metrics_json.observed_pool_trades.window_24h.buy_volume_usd", "EV-002", "981234.50", "usd"),
        ("top_10_pct_by_symbol.SOL", "EV-002", "59.50", "percent"),
        ("executive_summary", "EV-003", "57.70", "usd"),
    ):
        bad = _make_report(
            statement=f"Observed metric stood at {val}.",
            evidence_ids=[ev_id],
            numeric_claims=[
                {"metric": "bad", "value": val, "unit": unit, "evidence_id": ev_id, "evidence_field": bad_field, "display_precision": 2}
            ],
        )
        with pytest.raises(ReportValidationError, match="unsupported evidence_field"):
            validate_report_against_evidence(bad, pkg)


def test_numeric_claim_precision_omitted_stricter_and_coarser_boundaries() -> None:
    pkg = _make_package(
        (
            _ev(
                "EV-001",
                "token_market_snapshot",
                {"aggregated_price_usd": "0.999755"},
            ),
            _ev(
                "EV-002",
                "pool_snapshot",
                {"pool_quote_price_usd": "1.00249605455343489815911966906039806516874676"},
            ),
        )
    )

    # 1. Omitted display_precision (None) MUST NOT infer unlimited tolerance on rounded prose
    omitted_dp = _make_report(
        statement="USDC aggregated price was $1.00.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "usdc", "value": "0.999755", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"}
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(omitted_dp, pkg)

    # 2. Matching display_precision=2 for prose "$1.00" (diff 0.000245 <= 0.005) PASSES
    matching_dp = _make_report(
        statement="USDC aggregated price was $1.00.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "usdc", "value": "0.999755", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd", "display_precision": 2}
        ],
    )
    assert validate_report_against_evidence(matching_dp, pkg) == ["EV-001"]

    # 3. Coarser prose "$1.00" (2 dp) when claim declares display_precision=4 (tol 0.00005) STILL FAILS
    coarser_prose = _make_report(
        statement="USDC aggregated price was $1.00.",
        evidence_ids=["EV-001"],
        numeric_claims=[
            {"metric": "usdc", "value": "0.999755", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd", "display_precision": 4}
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(coarser_prose, pkg)

    # 4. More-precise prose "$1.002496" (6 dp, tol 5e-7) with display_precision=4 PASSES (stricter tolerance)
    stricter_prose = _make_report(
        statement="Pool quote price stood at $1.002496.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {
                "metric": "quote",
                "value": "1.00249605455343489815911966906039806516874676",
                "unit": "usd",
                "evidence_id": "EV-002",
                "evidence_field": "pool_quote_price_usd",
                "display_precision": 4,
            }
        ],
    )
    assert validate_report_against_evidence(stricter_prose, pkg) == ["EV-002"]

    # 5. Inaccurate 6-dp prose "$1.002499" (diff ~3e-6 > 5e-7) MUST STILL FAIL even with display_precision=4
    inaccurate_6dp = _make_report(
        statement="Pool quote price stood at $1.002499.",
        evidence_ids=["EV-002"],
        numeric_claims=[
            {
                "metric": "quote",
                "value": "1.00249605455343489815911966906039806516874676",
                "unit": "usd",
                "evidence_id": "EV-002",
                "evidence_field": "pool_quote_price_usd",
                "display_precision": 4,
            }
        ],
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(inaccurate_6dp, pkg)
