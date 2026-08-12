"""Immutable, contract-bound OHM/sUSDS Uniswap V3 LP strategy."""

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from almanak.framework.intents import AnyIntent, Intent
from almanak.framework.market import MarketSnapshot
from almanak.framework.market.errors import MarketSnapshotError
from almanak.framework.strategies import IntentStrategy, almanak_strategy
from almanak.framework.teardown import (
    PositionInfo,
    PositionType,
    TeardownAssetPolicy,
    TeardownPositionSummary,
    TeardownProfile,
)

logger = logging.getLogger(__name__)


@almanak_strategy(
    name="ohm_susds_uniswap_v3_bound_lp",
    description="Immutable contract-bound OHM/sUSDS Uniswap V3 LP with manual-only redemption",
    version="1.0.0",
    author="Almanak",
    tags=["lp", "uniswap-v3", "contract-bound", "manual-teardown"],
    supported_chains=["ethereum"],
    supported_protocols=["uniswap_v3"],
    intent_types=["LP_OPEN", "LP_CLOSE", "HOLD"],
    default_chain="ethereum",
    quote_asset="USD",
)
class OhmSusdsUniswapV3BoundLpStrategy(IntentStrategy):
    """Open and manually redeem only the approved OHM/sUSDS Uniswap V3 LP."""

    CHAIN = "ethereum"
    PROTOCOL = "uniswap_v3"
    POOL_ADDRESS = "0x0858e2b0f9d75f7300b38d64482ac2c8df06a755"
    FEE_TIER = 3000
    OHM_ADDRESS = "0x64aa3364f17a4d01c6f1751fd97c2bd3d7e7f1d5"
    SUSDS_ADDRESS = "0xa3931d71877c0e7a3148cb7eb4463524fec27fbd"
    POOL_TOKEN0_ADDRESS = OHM_ADDRESS
    POOL_TOKEN1_ADDRESS = SUSDS_ADDRESS
    MARKET_KEY = (
        "uniswap_v3:ethereum:0x0858e2b0f9d75f7300b38d64482ac2c8df06a755:3000:"
        "0x64aa3364f17a4d01c6f1751fd97c2bd3d7e7f1d5:"
        "0xa3931d71877c0e7a3148cb7eb4463524fec27fbd"
    )
    ATTESTATIONS = {
        "poolBinding": {
            "status": "VERIFIED",
            "version": 1,
            "fingerprint": "0f6108edf57caed3800714aad108b59b6201b50165150574079d8461454d0481",
        },
        "tokenBinding": {
            "status": "VERIFIED",
            "version": 1,
            "fingerprint": "0e3e66bfa9cbd8ff90d305d0831f9814fb1387a0660cd9919e5e1408d00f13c6",
        },
        "yieldPoolSourceBinding": {
            "status": "VERIFIED",
            "version": 1,
            "fingerprint": "b6daa94d2c78a0f4c0ee029464fc3c5eba7c0028652c44f28bdbd2b3604f41d9",
        },
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.portfolio_pct = self._decimal_config("portfolio_pct")
        self.max_exposure_pct = self._decimal_config("max_exposure_pct")
        self.stop_loss_pct = self._decimal_config("stop_loss_pct")
        self.max_slippage = self._decimal_config("max_slippage")
        self.range_half_width_pct = self._decimal_config("range_half_width_pct")
        self.force_action = str(self._config_value("force_action", "")).lower()

        self._position_id: str | None = None
        self._position_pool: str | None = self.POOL_ADDRESS
        self._position_protocol: str | None = self.PROTOCOL
        self._position_chain: str | None = self.CHAIN
        self._position_fee_tier: int | None = self.FEE_TIER
        self._position_token0: str | None = self.OHM_ADDRESS
        self._position_token1: str | None = self.SUSDS_ADDRESS
        self._entry_value_usd: Decimal | None = None
        self._entry_amount0: Decimal | None = None
        self._entry_amount1: Decimal | None = None
        self._pending_entry_value_usd: Decimal | None = None
        self._pending_entry_amount0: Decimal | None = None
        self._pending_entry_amount1: Decimal | None = None
        self._entry_timestamp: str | None = None
        self._range_lower: Decimal | None = None
        self._range_upper: Decimal | None = None
        self._loss_boundary_breached = False
        self._loss_boundary_timestamp: str | None = None
        self._last_loss_pct: Decimal | None = None
        self._binding_error: str | None = None

        self._validate_immutable_bindings()
        if self.portfolio_pct != self.max_exposure_pct:
            raise ValueError("portfolio_pct must equal immutable max_exposure_pct")
        if not (Decimal("0") < self.portfolio_pct <= Decimal("1")):
            raise ValueError("portfolio_pct must be in (0, 1]")
        if not (Decimal("0") < self.stop_loss_pct < Decimal("1")):
            raise ValueError("stop_loss_pct must be in (0, 1)")
        if not (Decimal("0") < self.max_slippage < self.range_half_width_pct < Decimal("1")):
            raise ValueError("range_half_width_pct must exceed max_slippage and be below 1")

    def _config_value(self, key: str, default: Any = None) -> Any:
        if isinstance(self.config, dict):
            return self.config.get(key, default)
        return getattr(self.config, key, default)

    def _decimal_config(self, key: str) -> Decimal:
        try:
            return Decimal(str(self._config_value(key)))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a decimal configuration value") from exc

    @staticmethod
    def _normalized(value: Any) -> str:
        return str(value).lower()

    def _validate_immutable_bindings(self, market: MarketSnapshot | None = None) -> None:
        """Reject any attempt to alter the attested execution contract."""
        expected = {
            "chain": self.CHAIN,
            "protocol": self.PROTOCOL,
            "pool_address": self.POOL_ADDRESS,
            "fee_tier": self.FEE_TIER,
            "market_key": self.MARKET_KEY,
            "teardown_policy": "MANUAL",
            "pool_token0_address": self.POOL_TOKEN0_ADDRESS,
            "pool_token1_address": self.POOL_TOKEN1_ADDRESS,
        }
        for key, required in expected.items():
            actual = self._config_value(key)
            if self._normalized(actual) != self._normalized(required):
                raise ValueError(f"immutable binding mismatch for {key}: expected {required}")

        for key, required_address in (("base_token", self.OHM_ADDRESS), ("quote_token", self.SUSDS_ADDRESS)):
            token = self._config_value(key)
            actual = token.get("address") if isinstance(token, dict) else None
            if self._normalized(actual) != required_address:
                raise ValueError(f"immutable binding mismatch for {key}.address")

        if self._normalized(self.chain) != self.CHAIN:
            raise ValueError("immutable binding mismatch for runtime chain")
        if not self.POOL_TOKEN0_ADDRESS < self.POOL_TOKEN1_ADDRESS:
            raise ValueError("verified Uniswap V3 token0/token1 ordering is invalid")
        if market is not None and getattr(market, "chain", self.CHAIN) not in (None, self.CHAIN):
            raise ValueError("immutable binding mismatch for market chain")
        if self._config_value("attestations") != self.ATTESTATIONS:
            raise ValueError("immutable attestation mismatch")

        if self._position_id is not None:
            for key, required in {
                "position_pool": self.POOL_ADDRESS,
                "position_protocol": self.PROTOCOL,
                "position_chain": self.CHAIN,
                "position_fee_tier": self.FEE_TIER,
                "position_token0": self.OHM_ADDRESS,
                "position_token1": self.SUSDS_ADDRESS,
            }.items():
                if self._normalized(getattr(self, f"_{key}")) != self._normalized(required):
                    raise ValueError(f"tracked position binding mismatch for {key}")

    def _validated(self, market: MarketSnapshot | None = None) -> str | None:
        try:
            self._validate_immutable_bindings(market)
        except ValueError as exc:
            self._binding_error = str(exc)
            return self._binding_error
        self._binding_error = None
        return None

    def _pool_price(self, market: MarketSnapshot) -> Decimal:
        envelope = market.pool_price(self.POOL_ADDRESS, chain=self.CHAIN)
        if self._normalized(getattr(envelope, "pool_address", "")) != self.POOL_ADDRESS:
            raise ValueError("exact-pool price response has a mismatched pool address")
        if int(getattr(envelope, "fee_tier", -1)) != self.FEE_TIER:
            raise ValueError("exact-pool price response has a mismatched fee tier")
        price = Decimal(str(envelope.price))
        if price <= 0:
            raise ValueError("exact pool returned non-positive price")
        return price

    def _exact_usd_prices(self, market: MarketSnapshot) -> tuple[Decimal, Decimal]:
        """Return OHM/USD from the bound pool and the independent sUSDS/USD quote.

        PoolPrice is token1 per token0. The attested canonical V3 ordering is
        OHM (token0) / sUSDS (token1), so OHM/USD is pool_price * sUSDS/USD.
        This deliberately never queries market.price(OHM).
        """
        pool_price = self._pool_price(market)
        susds_usd = Decimal(str(market.price(self.SUSDS_ADDRESS)))
        if susds_usd <= 0:
            raise ValueError("positive sUSDS/USD quote is required")
        return pool_price * susds_usd, susds_usd

    def _open_intent(self, market: MarketSnapshot) -> AnyIntent:
        pool_price = self._pool_price(market)
        ohm_usd, susds_usd = self._exact_usd_prices(market)
        ohm = market.balance(self.OHM_ADDRESS)
        susds = market.balance(self.SUSDS_ADDRESS)
        ohm_balance = Decimal(str(ohm.balance))
        susds_balance = Decimal(str(susds.balance))
        eligible_usd = ohm_balance * ohm_usd + susds_balance * susds_usd
        allocation_usd = eligible_usd * self.portfolio_pct
        if allocation_usd <= 0:
            raise ValueError("positive eligible exact-token value is required")

        amount0 = min(ohm_balance, (allocation_usd / Decimal("2")) / ohm_usd)
        amount1 = min(susds_balance, (allocation_usd / Decimal("2")) / susds_usd)
        if min(amount0, amount1) <= 0:
            raise ValueError("both exact LP token legs require positive wallet balances")

        self._pending_entry_amount0 = amount0
        self._pending_entry_amount1 = amount1
        self._pending_entry_value_usd = amount0 * ohm_usd + amount1 * susds_usd
        return Intent.lp_open(
            pool=self.POOL_ADDRESS,
            amount0=amount0,
            amount1=amount1,
            range_lower=pool_price * (Decimal("1") - self.range_half_width_pct),
            range_upper=pool_price * (Decimal("1") + self.range_half_width_pct),
            protocol=self.PROTOCOL,
            chain=self.CHAIN,
            max_slippage=self.max_slippage,
            require_two_sided_minimums=True,
        )

    def _close_intent(self) -> AnyIntent:
        if self._position_id is None:
            raise ValueError("manual close requested without an exact tracked LP position")
        return Intent.lp_close(
            position_id=self._position_id,
            pool=self.POOL_ADDRESS,
            collect_fees=True,
            protocol=self.PROTOCOL,
            chain=self.CHAIN,
        )

    def decide(self, market: MarketSnapshot) -> AnyIntent:
        binding_error = self._validated(market)
        if binding_error:
            return Intent.hold(reason=f"Immutable binding validation failed: {binding_error}")

        if self.force_action not in ("", "open", "close"):
            return Intent.hold(reason="force_action must be open, close, or empty")
        if self.force_action == "close":
            try:
                return self._close_intent()
            except ValueError as exc:
                return Intent.hold(reason=str(exc))

        if self._position_id is not None:
            try:
                ohm_usd, susds_usd = self._exact_usd_prices(market)
            except (MarketSnapshotError, ValueError, KeyError) as exc:
                return Intent.hold(reason=f"Exact-pool LP valuation unavailable; exposure unchanged: {exc}")
            if (
                self._entry_value_usd is None
                or self._entry_value_usd <= 0
                or self._entry_amount0 is None
                or self._entry_amount1 is None
            ):
                return Intent.hold(reason="Exact-pool LP entry mark unavailable; exposure unchanged")
            current_value = self._entry_amount0 * ohm_usd + self._entry_amount1 * susds_usd
            self._last_loss_pct = max(Decimal("0"), (self._entry_value_usd - current_value) / self._entry_value_usd)
            if self._last_loss_pct >= self.stop_loss_pct:
                self._loss_boundary_breached = True
                self._loss_boundary_timestamp = datetime.now(UTC).isoformat()
            if self._loss_boundary_breached:
                return Intent.hold(reason="10% loss boundary breached; no new exposure and manual redemption required")
            return Intent.hold(reason="Exact bound LP monitored; manual teardown only")

        if self._loss_boundary_breached:
            return Intent.hold(reason="Loss boundary remains breached; manual redemption required")
        try:
            return self._open_intent(market)
        except (MarketSnapshotError, ValueError, KeyError) as exc:
            return Intent.hold(reason=f"Exact-pool LP entry unavailable: {exc}")

    def on_intent_executed(self, intent: Any, success: bool, result: Any) -> None:
        if not success:
            return
        intent_type = getattr(getattr(intent, "intent_type", None), "value", None)
        if intent_type == "LP_OPEN":
            pool_address = getattr(result, "pool_address", self.POOL_ADDRESS)
            if self._normalized(pool_address) != self.POOL_ADDRESS:
                self._binding_error = "opened position did not attest to the exact approved pool"
                raise ValueError(self._binding_error)
            position_id = getattr(result, "position_id", None)
            if position_id is None:
                raise ValueError("LP open succeeded without an exact position ID")
            self._position_id = str(position_id)
            self._position_pool = self.POOL_ADDRESS
            self._position_protocol = self.PROTOCOL
            self._position_chain = self.CHAIN
            self._position_fee_tier = self.FEE_TIER
            self._position_token0 = self.OHM_ADDRESS
            self._position_token1 = self.SUSDS_ADDRESS
            self._entry_value_usd = self._pending_entry_value_usd
            self._entry_amount0 = self._pending_entry_amount0
            self._entry_amount1 = self._pending_entry_amount1
            if (
                self._entry_value_usd is None
                or self._entry_value_usd <= 0
                or self._entry_amount0 is None
                or self._entry_amount1 is None
            ):
                raise ValueError("LP open succeeded without an exact-pool entry mark")
            self._entry_timestamp = datetime.now(UTC).isoformat()
            self._range_lower = Decimal(str(intent.range_lower))
            self._range_upper = Decimal(str(intent.range_upper))
        elif intent_type == "LP_CLOSE":
            self._position_id = None
            self._position_pool = None
            self._position_protocol = None
            self._position_chain = None
            self._position_fee_tier = None
            self._position_token0 = None
            self._position_token1 = None
            self._entry_value_usd = None
            self._entry_amount0 = None
            self._entry_amount1 = None
            self._entry_timestamp = None
            self._range_lower = None
            self._range_upper = None

    def get_persistent_state(self) -> dict[str, Any]:
        return {
            "position_id": self._position_id,
            "position_pool": self._position_pool if self._position_id else None,
            "position_protocol": self._position_protocol if self._position_id else None,
            "position_chain": self._position_chain if self._position_id else None,
            "position_fee_tier": self._position_fee_tier if self._position_id else None,
            "position_token0": self._position_token0 if self._position_id else None,
            "position_token1": self._position_token1 if self._position_id else None,
            "entry_value_usd": str(self._entry_value_usd) if self._entry_value_usd is not None else None,
            "entry_amount0": str(self._entry_amount0) if self._entry_amount0 is not None else None,
            "entry_amount1": str(self._entry_amount1) if self._entry_amount1 is not None else None,
            "entry_timestamp": self._entry_timestamp,
            "range_lower": str(self._range_lower) if self._range_lower is not None else None,
            "range_upper": str(self._range_upper) if self._range_upper is not None else None,
            "loss_boundary_breached": self._loss_boundary_breached,
            "loss_boundary_timestamp": self._loss_boundary_timestamp,
            "last_loss_pct": str(self._last_loss_pct) if self._last_loss_pct is not None else None,
            "binding_error": self._binding_error,
        }

    def load_persistent_state(self, state: dict[str, Any]) -> None:
        if not state:
            return
        self._position_id = str(state["position_id"]) if state.get("position_id") is not None else None
        self._position_pool = state.get("position_pool")
        self._position_protocol = state.get("position_protocol")
        self._position_chain = state.get("position_chain")
        self._position_fee_tier = state.get("position_fee_tier")
        self._position_token0 = state.get("position_token0")
        self._position_token1 = state.get("position_token1")
        self._entry_value_usd = Decimal(state["entry_value_usd"]) if state.get("entry_value_usd") else None
        self._entry_amount0 = Decimal(state["entry_amount0"]) if state.get("entry_amount0") else None
        self._entry_amount1 = Decimal(state["entry_amount1"]) if state.get("entry_amount1") else None
        self._entry_timestamp = state.get("entry_timestamp")
        self._range_lower = Decimal(state["range_lower"]) if state.get("range_lower") else None
        self._range_upper = Decimal(state["range_upper"]) if state.get("range_upper") else None
        self._loss_boundary_breached = bool(state.get("loss_boundary_breached", False))
        self._loss_boundary_timestamp = state.get("loss_boundary_timestamp")
        self._last_loss_pct = Decimal(state["last_loss_pct"]) if state.get("last_loss_pct") else None
        self._binding_error = state.get("binding_error")
        if self._position_id is not None:
            for key, required in {
                "position_pool": self.POOL_ADDRESS,
                "position_protocol": self.PROTOCOL,
                "position_chain": self.CHAIN,
                "position_fee_tier": self.FEE_TIER,
                "position_token0": self.OHM_ADDRESS,
                "position_token1": self.SUSDS_ADDRESS,
            }.items():
                if self._normalized(state.get(key)) != self._normalized(required):
                    self._binding_error = f"tracked position binding mismatch for {key}"

    def get_open_positions(self) -> TeardownPositionSummary:
        if self._position_id is None:
            return TeardownPositionSummary.empty(getattr(self, "deployment_id", "ohm_susds_uniswap_v3_bound_lp"))
        self._validate_immutable_bindings()
        return TeardownPositionSummary(
            deployment_id=getattr(self, "deployment_id", "ohm_susds_uniswap_v3_bound_lp"),
            timestamp=datetime.now(UTC),
            positions=[PositionInfo(
                position_type=PositionType.LP,
                position_id=self._position_id,
                chain=self.CHAIN,
                protocol=self.PROTOCOL,
                value_usd=self._entry_value_usd or Decimal("0"),
                details={"pool": self.POOL_ADDRESS, "fee_tier": self.FEE_TIER},
            )],
        )

    def get_teardown_profile(self) -> TeardownProfile:
        return TeardownProfile(
            natural_exit_assets=["OHM", "sUSDS"],
            original_entry_assets=["OHM", "sUSDS"],
            chains_involved=[self.CHAIN],
            has_lp_positions=True,
            preferred_asset_policy=TeardownAssetPolicy.KEEP_OUTPUTS,
        )

    def generate_teardown_intents(self, mode: Any = None, market: MarketSnapshot | None = None) -> list[AnyIntent]:
        if self._position_id is None:
            return []
        self._validate_immutable_bindings(market)
        return [self._close_intent()]

    def get_status(self) -> dict[str, Any]:
        return {
            "strategy": "ohm_susds_uniswap_v3_bound_lp",
            "chain": self.CHAIN,
            "protocol": self.PROTOCOL,
            "pool": self.POOL_ADDRESS,
            "position_id": self._position_id,
            "entry_value_usd": str(self._entry_value_usd) if self._entry_value_usd is not None else None,
            "last_loss_pct": str(self._last_loss_pct) if self._last_loss_pct is not None else None,
            "loss_boundary_breached": self._loss_boundary_breached,
            "teardown_policy": "MANUAL",
            "binding_error": self._binding_error,
        }
