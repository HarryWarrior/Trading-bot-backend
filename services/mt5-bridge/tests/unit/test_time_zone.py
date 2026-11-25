"""Unit tests for DST-aware broker server timezone conversion in mt5-bridge."""

from datetime import UTC, datetime

import pytest

from mt5_bridge_service.domain.time import ZoneConverter


def test_zone_converter_handles_us_dst_transition_for_ftmo_style_broker():
    # America/New_York+7: winter = GMT+2, summer = GMT+3
    conv = ZoneConverter("America/New_York+7")

    winter_utc = conv.to_utc(datetime(2026, 1, 15, 12, 0))
    summer_utc = conv.to_utc(datetime(2026, 7, 15, 12, 0))

    assert winter_utc == datetime(2026, 1, 15, 10, 0, tzinfo=UTC)
    assert summer_utc == datetime(2026, 7, 15, 9, 0, tzinfo=UTC)


def test_zone_converter_rejects_invalid_spec():
    with pytest.raises(ValueError):
        ZoneConverter("Invalid/Zone")
