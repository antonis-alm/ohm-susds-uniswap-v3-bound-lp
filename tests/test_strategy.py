"""Contract tests for the immutable OHM/sUSDS Uniswap V3 LP strategy."""

import copy
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from strategy import OhmSusdsUniswapV3BoundLpStrategy


ROOT = Path(__file__).parent.parent


def config() -> dict:
    return json.loads((ROOT / "config.json").read_text())


class ExactMarket:
    chain = "ethereum"

    def __init__(self, *, ohm=Decimal("10"), susds=Decimal("1000"), pool_price=Decimal("100")):
        self.ohm = ohm
        self.susds = susds
        self.pool_price_value = pool_price
        self.price_requests = []

    def pool_price(self, address, *, chain):
        assert address == OhmSusdsUniswapV3BoundLpStrategy.POOL_ADDRESS
        assert chain == "ethereum"
        return SimpleNamespace(
            price=self.pool_price_value,
            pool_address=address,
            fee_tier=3000,
        )

    def price(self, address):
        self.price_requests.append(address)
        if address == OhmSusdsUniswapV3BoundLpStrategy.OHM_ADDRESS:
            raise AssertionError("strategy must never request independent OHM/USD pricing")
        if address == OhmSusdsUniswapV3BoundLpStrategy.SUSDS_ADDRESS:
            return Decimal("1")
        raise KeyError(address)

    def balance(self, address):
        if address == OhmSusdsUniswapV3BoundLpStrategy.OHM_ADDRESS:
            return SimpleNamespace(balance=self.ohm, balance_usd=self.ohm * Decimal("100"))
        if address == OhmSusdsUniswapV3BoundLpStrategy.SUSDS_ADDRESS:
            return SimpleNamespace(balance=self.susds, balance_usd=self.susds)
        raise KeyError(address)



@pytest.fixture
def strategy():
    return OhmSusdsUniswapV3BoundLpStrategy(
        config=config(), chain="ethereum", wallet_address="0x" + "1" * 40
    )


def intent_type(intent):
    return getattr(intent.intent_type, "value", str(intent.intent_type))


def test_config_is_the_exact_execution_contract():
    loaded = config()
    assert loaded["chain"] == "ethereum"
    assert loaded["protocol"] == "uniswap_v3"
    assert loaded["pool_address"] == OhmSusdsUniswapV3BoundLpStrategy.POOL_ADDRESS
    assert loaded["fee_tier"] == 3000
    assert loaded["range_half_width_pct"] == "0.05"
    assert [item["address"] for item in loaded["token_funding"]] == [
        OhmSusdsUniswapV3BoundLpStrategy.OHM_ADDRESS,
        OhmSusdsUniswapV3BoundLpStrategy.SUSDS_ADDRESS,
    ]
    assert all(item["amount"] == "0" for item in loaded["token_funding"])


def test_permissions_are_limited_to_exact_lp_assets():
    permissions = json.loads((ROOT / "permissions.json").read_text())
    addresses = {entry["address"].lower() for entry in permissions}
    assert OhmSusdsUniswapV3BoundLpStrategy.OHM_ADDRESS in addresses
    assert OhmSusdsUniswapV3BoundLpStrategy.SUSDS_ADDRESS in addresses
    assert "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48" not in addresses


def test_altered_pool_binding_fails_closed():
    altered = config()
    altered["pool_address"] = "0x0000000000000000000000000000000000000001"
    with pytest.raises(ValueError, match="immutable binding mismatch for pool_address"):
        OhmSusdsUniswapV3BoundLpStrategy(config=altered, chain="ethereum", wallet_address="0x" + "1" * 40)


def test_entry_uses_exact_pool_and_never_exceeds_ten_percent(strategy):
    market = ExactMarket()
    intent = strategy.decide(market)
    assert intent_type(intent) == "LP_OPEN"
    assert intent.pool == strategy.POOL_ADDRESS
    assert intent.protocol == "uniswap_v3"
    assert intent.max_slippage == Decimal("0.005")
    assert intent.require_two_sided_minimums is True
    assert intent.amount0 == Decimal("1")
    assert intent.amount1 == Decimal("100")
    assert intent.range_lower == Decimal("95")
    assert intent.range_upper == Decimal("105")
    assert market.price_requests == [strategy.SUSDS_ADDRESS]


def test_missing_second_leg_holds_without_swap(strategy):
    intent = strategy.decide(ExactMarket(susds=Decimal("0")))
    assert intent_type(intent) == "HOLD"
    assert "positive wallet balances" in intent.reason


def test_unavailable_susds_quote_fails_closed_without_ohm_oracle(strategy):
    class UnpricedSusdsMarket(ExactMarket):
        def price(self, address):
            self.price_requests.append(address)
            raise ValueError("sUSDS/USD unavailable")

    market = UnpricedSusdsMarket()
    result = strategy.decide(market)
    assert intent_type(result) == "HOLD"
    assert "Exact-pool LP entry unavailable" in result.reason
    assert market.price_requests == [strategy.SUSDS_ADDRESS]


def test_exact_ten_percent_loss_pauses_without_auto_redemption(strategy):
    strategy._position_id = "123"
    strategy._entry_value_usd = Decimal("100")
    strategy._entry_amount0 = Decimal("1")
    strategy._entry_amount1 = Decimal("0")
    market = ExactMarket(pool_price=Decimal("90"))
    result = strategy.decide(market)
    assert intent_type(result) == "HOLD"
    assert strategy._loss_boundary_breached is True
    assert strategy._last_loss_pct == Decimal("0.10")
    assert "manual redemption" in result.reason
    assert market.price_requests == [strategy.SUSDS_ADDRESS]


def test_loss_below_boundary_only_monitors(strategy):
    strategy._position_id = "123"
    strategy._entry_value_usd = Decimal("100")
    strategy._entry_amount0 = Decimal("1")
    strategy._entry_amount1 = Decimal("0")
    result = strategy.decide(ExactMarket(pool_price=Decimal("90.01")))
    assert intent_type(result) == "HOLD"
    assert strategy._loss_boundary_breached is False
    assert strategy._last_loss_pct < Decimal("0.10")
    assert "manual teardown only" in result.reason


def test_manual_teardown_closes_exact_position_and_keeps_outputs(strategy):
    strategy._position_id = "123"
    strategy._entry_value_usd = Decimal("100")
    intents = strategy.generate_teardown_intents(market=ExactMarket())
    assert len(intents) == 1
    close = intents[0]
    assert intent_type(close) == "LP_CLOSE"
    assert close.position_id == "123"
    assert close.pool == strategy.POOL_ADDRESS
    assert close.protocol == "uniswap_v3"
    assert close.collect_fees is True
    profile = strategy.get_teardown_profile()
    assert profile.preferred_asset_policy.value == "keep_outputs"
    assert profile.natural_exit_assets == ["OHM", "sUSDS"]


def test_teardown_rejects_tampered_persisted_position(strategy):
    state = strategy.get_persistent_state()
    state.update({
        "position_id": "123",
        "position_pool": "0x0000000000000000000000000000000000000001",
        "position_protocol": "uniswap_v3",
        "position_chain": "ethereum",
        "position_fee_tier": 3000,
        "position_token0": strategy.OHM_ADDRESS,
        "position_token1": strategy.SUSDS_ADDRESS,
        "entry_value_usd": "100",
    })
    strategy.load_persistent_state(copy.deepcopy(state))
    with pytest.raises(ValueError, match="tracked position binding mismatch"):
        strategy.generate_teardown_intents(market=ExactMarket())


@pytest.mark.parametrize("action", ["open", "close"])
def test_force_actions_are_limited_to_exact_lp_operations(action):
    configured = config()
    configured["force_action"] = action
    strategy = OhmSusdsUniswapV3BoundLpStrategy(config=configured, chain="ethereum", wallet_address="0x" + "1" * 40)
    if action == "close":
        strategy._position_id = "123"
        strategy._entry_value_usd = Decimal("100")
    result = strategy.decide(ExactMarket())
    assert intent_type(result) == ("LP_OPEN" if action == "open" else "LP_CLOSE")
