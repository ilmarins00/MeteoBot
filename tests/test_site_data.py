import pytest

from api_builder import build_full_site_json, validate_site_data
from config import CITY_ZONES
from io_ingest import _reconcile_wmo_precipitation


def _bulletin():
    return {
        "current": {"temp_c": 20.0, "wmo_code": 0},
        "risk_panel": {},
        "hourly": [
            {
                "time": f"{hour:02d}:00",
                "T": 20.0,
                "RH": 50.0,
                "wind": 5.0,
                "precip": 0.0,
                "cloud": 0.0,
                "wmo_code": 0,
            }
            for hour in range(24)
        ],
    }


def _site_zones():
    days = {
        key: _bulletin()
        for key in ("oggi", "domani", "dopodomani", "giorno4", "giorno5")
    }
    return {
        "zones": {
            zone_id: {"days": days}
            for zone_id in CITY_ZONES
        }
    }


def test_site_payload_rejects_missing_zone():
    zones = _site_zones()
    zones["zones"].pop(next(iter(CITY_ZONES)))

    assert "zone mancanti" in validate_site_data(_bulletin(), zones)


def test_site_payload_rejects_rain_with_clear_sky_code():
    zones = _site_zones()
    first_zone = next(iter(CITY_ZONES))
    hour = zones["zones"][first_zone]["days"]["oggi"]["hourly"][0]
    hour["precip"] = 1.0

    assert "pioggia incompatibile con cielo sereno" in validate_site_data(_bulletin(), zones)


def test_invalid_site_payload_does_not_replace_published_file(tmp_path):
    destination = tmp_path / "site_data.json"
    destination.write_text('{"valid": true}', encoding="utf-8")
    zones = _site_zones()
    zones["zones"].pop(next(iter(CITY_ZONES)))

    with pytest.raises(ValueError, match="Payload sito non pubblicato"):
        build_full_site_json(_bulletin(), zones, None, str(destination))

    assert destination.read_text(encoding="utf-8") == '{"valid": true}'


@pytest.mark.parametrize(
    ("precip", "expected_wmo"),
    [(1.0, 61), (2.5, 63), (7.5, 65)],
)
def test_rainfall_does_not_keep_clear_sky_code(precip, expected_wmo):
    assert _reconcile_wmo_precipitation(0, precip) == expected_wmo


def test_wmo_reconciliation_preserves_non_clear_codes():
    assert _reconcile_wmo_precipitation(3, 10.0) == 3
