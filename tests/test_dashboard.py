"""Tests for the immutable exact-pool LP dashboard."""

import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch


class _TestLPDashboardConfig:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


template_module = ModuleType("almanak.framework.dashboard.templates")
template_module.LPDashboardConfig = _TestLPDashboardConfig
template_module.prepare_lp_session_state = MagicMock()
template_module.render_lp_dashboard = MagicMock()
sys.modules.setdefault("streamlit", MagicMock())
sys.modules.setdefault("almanak.framework.dashboard.templates", template_module)

from dashboard import ui


CONFIG = {
    "chain": "ethereum",
    "protocol": "uniswap_v3",
    "pool_address": "0x0858e2b0f9d75f7300b38d64482ac2c8df06a755",
    "fee_tier": 3000,
    "base_token": {"symbol": "OHM", "address": "0x64aa3364f17a4d01c6f1751fd97c2bd3d7e7f1d5"},
    "quote_token": {"symbol": "sUSDS", "address": "0xa3931d71877c0e7a3148cb7eb4463524fec27fbd"},
    "range_half_width_pct": "0.05",
    "attestations": {
        "poolBinding": {"status": "VERIFIED"},
        "tokenBinding": {"status": "VERIFIED"},
    },
}

STATE = {
    "position_id": "12345",
    "entry_value_usd": "100.00",
    "entry_amount0": "2",
    "entry_amount1": "40",
    "pool_price": "30",
    "susds_usd_price": "1",
    "last_loss_pct": "0.10",
    "loss_boundary_breached": True,
    "range_lower": "28.5",
    "range_upper": "31.5",
}


def test_exact_pool_value_uses_bound_pool_quote() -> None:
    assert ui._exact_pool_value(STATE) == Decimal("100")


def test_immutable_panel_renders_required_status_without_controls() -> None:
    streamlit = MagicMock()
    columns = [MagicMock() for _ in range(4)]
    streamlit.columns.return_value = columns

    with patch.object(ui, "st", streamlit):
        ui._render_immutable_status(CONFIG, STATE)

    metric_labels = [call.args[0] for column in columns for call in column.metric.call_args_list]
    assert metric_labels == [
        "LP NFT position ID",
        "Entry exact-pool value",
        "Current exact-pool value",
        "Loss from entry",
    ]
    streamlit.error.assert_any_call(
        "10% loss boundary breached — exposure remains unchanged; manual redemption is required."
    )
    rendered_text = "\n".join(str(call) for call in streamlit.warning.call_args_list)
    assert "MANUAL teardown-only" in rendered_text
    assert "KEEP_OUTPUTS" in rendered_text
    assert not streamlit.button.called


def test_dashboard_builds_attested_uniswap_template_config() -> None:
    streamlit = MagicMock()
    prepared_state = dict(STATE)
    api_client = MagicMock()

    with (
        patch.object(ui, "st", streamlit),
        patch.object(ui, "prepare_lp_session_state", return_value=prepared_state) as prepare,
        patch.object(ui, "render_lp_dashboard") as render_template,
    ):
        ui.render_custom_dashboard("deployment-1", CONFIG, api_client, STATE)

    config = prepare.call_args.kwargs["config"]
    assert config.protocol == "uniswap_v3"
    assert config.token0 == "OHM"
    assert config.token1 == "sUSDS"
    assert config.fee_tier == "0.30%"
    assert config.chain == "ethereum"
    assert config.pool_address == CONFIG["pool_address"]
    render_template.assert_called_once_with("deployment-1", CONFIG, prepared_state, config, api_client=api_client)


def test_dashboard_has_no_action_controls() -> None:
    source = Path(ui.__file__).read_text()
    for forbidden in ("st.button(", "st.selectbox(", "st.radio(", "st.form_submit_button("):
        assert forbidden not in source
