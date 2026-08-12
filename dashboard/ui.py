"""Dashboard for the immutable, exact-pool OHM/sUSDS Uniswap V3 LP."""

from decimal import Decimal, InvalidOperation
from typing import Any

import streamlit as st

from almanak.framework.dashboard.templates import (
    LPDashboardConfig,
    prepare_lp_session_state,
    render_lp_dashboard,
)


def _decimal(value: Any) -> Decimal | None:
    """Return a display-safe decimal without treating missing data as zero."""
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _usd(value: Decimal | None) -> str:
    return f"${value:,.2f}" if value is not None else "Unavailable"


def _pct(value: Decimal | None) -> str:
    return f"{value * Decimal('100'):.2f}%" if value is not None else "Unavailable"


def _token(config: dict[str, Any], key: str, fallback: str) -> tuple[str, str]:
    token = config.get(key, {})
    if not isinstance(token, dict):
        return fallback, "Unavailable"
    return str(token.get("symbol", fallback)), str(token.get("address", "Unavailable"))


def _exact_pool_value(state: dict[str, Any]) -> Decimal | None:
    """Value persisted LP quantities only from the approved pool quote."""
    amount0 = _decimal(state.get("entry_amount0"))
    amount1 = _decimal(state.get("entry_amount1"))
    pool_price = _decimal(state.get("exact_pool_price", state.get("pool_price")))
    susds_usd = _decimal(state.get("susds_usd_price", state.get("quote_token_usd")))
    if None not in (amount0, amount1, pool_price, susds_usd):
        return amount0 * pool_price * susds_usd + amount1 * susds_usd
    return _decimal(state.get("current_exact_pool_value_usd", state.get("total_value_usd")))


def _render_immutable_status(strategy_config: dict[str, Any], state: dict[str, Any]) -> None:
    """Render immutable bindings and manual-only safety posture; no controls."""
    token0, token0_address = _token(strategy_config, "base_token", "OHM")
    token1, token1_address = _token(strategy_config, "quote_token", "sUSDS")
    pool = str(strategy_config.get("pool_address", "Unavailable"))
    protocol = str(strategy_config.get("protocol", "uniswap_v3"))
    chain = str(strategy_config.get("chain", "ethereum"))
    fee_tier = strategy_config.get("fee_tier", "Unavailable")
    range_width = _decimal(strategy_config.get("range_half_width_pct", "0.05"))

    st.subheader("Immutable Exact-Pool Binding")
    st.caption("This dashboard is informational. It cannot substitute pools, swap assets, migrate liquidity, or redeem the LP.")
    st.markdown(
        f"**Protocol / chain:** `{protocol}` / `{chain}`  \\n**Approved pool:** `{pool}`  \\n**Fee tier:** `{fee_tier}` (0.30%)  \\n**Token0:** {token0} `{token0_address}`  \\n**Token1:** {token1} `{token1_address}`"
    )

    attestations = strategy_config.get("attestations", {})
    if not isinstance(attestations, dict):
        attestations = {}
    statuses = [
        f"{name}: {details.get('status', 'UNAVAILABLE')}"
        for name, details in attestations.items()
        if isinstance(details, dict)
    ]
    if statuses and all("VERIFIED" in status for status in statuses):
        st.success("Attestation state: " + " | ".join(statuses))
    else:
        st.warning("Attestation state: " + (" | ".join(statuses) or "Unavailable"))

    binding_error = state.get("binding_error")
    if binding_error:
        st.error(f"Binding validation error: {binding_error}")

    st.subheader("Position and Exact-Pool Valuation")
    entry_value = _decimal(state.get("entry_value_usd"))
    current_value = _exact_pool_value(state)
    loss_pct = _decimal(state.get("last_loss_pct"))
    breach = bool(state.get("loss_boundary_breached", False))
    configured_range = _pct(range_width)
    lower = _decimal(state.get("range_lower"))
    upper = _decimal(state.get("range_upper"))

    columns = st.columns(4)
    columns[0].metric("LP NFT position ID", str(state.get("position_id") or "No active position"))
    columns[1].metric("Entry exact-pool value", _usd(entry_value))
    columns[2].metric("Current exact-pool value", _usd(current_value))
    columns[3].metric("Loss from entry", _pct(loss_pct), delta=None)
    st.markdown(
        f"**Configured range:** ±{configured_range} around entry pool price"
        + (f"  \\n**Active range:** `{lower}` to `{upper}`" if lower is not None and upper is not None else "")
    )

    if breach:
        st.error("10% loss boundary breached — exposure remains unchanged; manual redemption is required.")
    else:
        st.success("10% loss boundary: not breached.")

    st.subheader("Exit Policy")
    st.warning(
        "**MANUAL teardown-only · KEEP_OUTPUTS** — a manual teardown closes only this LP NFT and keeps OHM/sUSDS outputs. "
        "No automatic redeem, swap, pool substitution, or migration is available."
    )


def render_custom_dashboard(
    deployment_id: str,
    strategy_config: dict[str, Any],
    api_client: Any,
    session_state: dict[str, Any],
) -> None:
    """Render the bound-pool safety panel plus the standard LP audit template."""
    token0, token0_address = _token(strategy_config, "base_token", "OHM")
    token1, token1_address = _token(strategy_config, "quote_token", "sUSDS")
    config = LPDashboardConfig(
        protocol="uniswap_v3",
        token0=token0,
        token1=token1,
        fee_tier="0.30%",
        chain="ethereum",
        pool_address=str(strategy_config.get("pool_address", "")) or None,
        token0_address=token0_address if token0_address != "Unavailable" else None,
        token1_address=token1_address if token1_address != "Unavailable" else None,
    )
    prepared_state = prepare_lp_session_state(
        api_client,
        session_state=session_state,
        config=config,
        deployment_id=deployment_id,
    )

    st.title("Immutable OHM/sUSDS Exact-Pool LP")
    _render_immutable_status(strategy_config, prepared_state)
    render_lp_dashboard(deployment_id, strategy_config, prepared_state, config, api_client=api_client)
