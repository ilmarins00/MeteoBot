"""Rigenera il payload web senza inviare notifiche o messaggi esterni."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import datetime
from zoneinfo import ZoneInfo

from api_builder import (
    build_bulletin_json, build_full_site_json, validate_bulletin_data,
    validate_zone_data,
)
from config import CITY_ZONES, LATITUDE, LONGITUDE, MARINE_POINTS
from engine import run_pipeline
from io_ingest import (
    build_day_hourly_list, build_day_obs, build_marine_day_summary,
    fetch_arpal_alert, fetch_forecast_3days,
)
from logic import assess_phenomena_risks, hazard_probability, livello_attenzione, maltempo_score

_TZ_ROME = ZoneInfo("Europe/Rome")
_GIORNI_IT = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
_MESI_IT = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
            "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]
_DAY_OFFSETS = {"day0": 0, "day1": 1, "day2": 2, "day3": 3, "day4": 4}


def _format_date_it(d: datetime.date) -> str:
    return f"{_GIORNI_IT[d.weekday()]} {d.day} {_MESI_IT[d.month - 1]} {d.year}"


# Formato breve "[numero] [mese]" (es. "12 Settembre"), usato per le schede
# giorno 4/5 che sono solo una tendenza (nessun nome tipo "oggi"/"domani").
def _format_date_short_it(d: datetime.date) -> str:
    return f"{d.day} {_MESI_IT[d.month - 1].capitalize()}"


def build_day(forecast, day_key, label, arpal_alert=None, region="liguria"):
    day_data = forecast[day_key]
    obs = build_day_obs(day_data, forecast["model_primary"])
    marine_summary = build_marine_day_summary(forecast.get("marine"), day_key)
    obs.update({
        "marine_storm_score": marine_summary.get("score", 0),
        "marine_point_count": marine_summary.get("point_count", 0),
        "marine_storm_sector": marine_summary.get("sector"),
        "marine_storm_trigger": marine_summary.get("trigger", False),
        "thetae_850hPa": marine_summary.get("thetae_850hPa"),
        "thetaw_850hPa": marine_summary.get("thetaw_850hPa"),
        "thermal_advection_500hPa_K_h": marine_summary.get("thermal_advection_500hPa_K_h"),
        "vertical_velocity_700hPa_hpa_h": marine_summary.get("vertical_velocity_700hPa_hpa_h"),
        "geopotential_1_5PVU_m": marine_summary.get("geopotential_1_5PVU_m"),
    })
    hourly = build_day_hourly_list(
        day_data,
        day_hourly_secondary=forecast.get(f"{day_key}_icon"),
        primary_label="arome",
        secondary_label="icon",
    )
    result = run_pipeline(obs, hourly)
    rain = {"1h": float(obs.get("precip_rate_mm_h", 0) or 0), "24h": float(obs.get("rain_24h_mm", 0) or 0)}
    score = maltempo_score(result["params"], rain)
    level, emoji = livello_attenzione(score)
    probability = hazard_probability(result["params"])
    risks = assess_phenomena_risks(result["params"], obs, hourly, hazard_prob_pct=probability)
    hazards = result.get("hazards_dict", {"reali": [], "potenziali": []})
    target_date = datetime.datetime.now(_TZ_ROME).date() + datetime.timedelta(days=_DAY_OFFSETS.get(day_key, 0))
    return build_bulletin_json(
        result=result, obs=obs, hourly=hourly, risks=risks, m_score=score,
        livello=level, emoji_liv=emoji, prob_pct=probability,
        hazards_reali=hazards.get("reali", []),
        hazards_potenziali=hazards.get("potenziali", []), narrativa=None,
        day_label=label, date_str=_format_date_short_it(target_date), model_label=forecast["model_primary"],
        arpal_alert=arpal_alert, region=region,
    )


def build_location(lat, lon, label=None, note=None, arpal_alert=None, region="liguria",
                   marine_points=None):
    forecast = fetch_forecast_3days(lat=lat, lon=lon, marine_points=marine_points)
    days = {
        "oggi": build_day(forecast, "day0", "OGGI", arpal_alert, region=region),
        "domani": build_day(forecast, "day1", "DOMANI", arpal_alert, region=region),
        "dopodomani": build_day(forecast, "day2", "DOPODOMANI", arpal_alert, region=region),
        "giorno4": build_day(forecast, "day3", "GIORNO 4", arpal_alert, region=region),
        "giorno5": build_day(forecast, "day4", "GIORNO 5", arpal_alert, region=region),
    }
    result = dict(days["oggi"])
    result["days"] = days
    if label:
        result["label"] = label
        result["note_locale"] = note
        for day in days.values():
            day["label"] = label
            day["note_locale"] = note
    return result


def _load_previous(path="docs/site_data.json"):
    """Ultimo site_data.json pubblicato, usato come rete di sicurezza se un
    fetch fallisce (es. timeout Open-Meteo su una singola zona): meglio dati
    di 10-15 minuti fa che un sito rotto o senza quella sezione."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def main():
    previous = _load_previous()

    print("[arpal] Verifico lo stato di allerta ufficiale...")
    arpal_alert = fetch_arpal_alert()
    if arpal_alert.get("ok"):
        print(f"[arpal] Livello rilevato: {arpal_alert['level']} — {arpal_alert.get('title')}")
    else:
        print(f"[arpal] Non disponibile: {arpal_alert.get('error')}")
        prev_alert = (previous or {}).get("forecast", {}).get("official_alert", {})
        if prev_alert.get("level") and "automaticamente" in (prev_alert.get("note") or ""):
            arpal_alert = {
                "ok": True,
                "level": prev_alert["level"],
                "title": prev_alert.get("status"),
                "risk_types": prev_alert.get("risk_types"),
                "message_datetime": prev_alert.get("message_datetime"),
                "source_url": prev_alert.get("url"),
                "stale": True,
            }
            print(f"[arpal] Riuso ultima lettura nota: {arpal_alert['level']}")

    try:
        general = build_location(LATITUDE, LONGITUDE, arpal_alert=arpal_alert)
        validation_error = validate_bulletin_data(general, "previsione generale")
        if validation_error:
            raise ValueError(validation_error)
    except Exception as e:
        print(f"[generale] Fetch fallito ({e}), riuso l'ultima versione pubblicata")
        general = previous.get("forecast") if previous else None
        if general is not None:
            validation_error = validate_bulletin_data(general, "previsione generale precedente")
            if validation_error:
                print(f"[generale] Versione precedente non valida: {validation_error}")
                general = None
    if general is None:
        print("[generale] Nessun dato disponibile (nuovo/nè fresco nè precedente): esco senza scrivere nulla")
        sys.exit(1)

    prev_zones = (previous or {}).get("areas", {}).get("zones", {})
    zones = {}
    # Ogni zona scrive solo nella propria chiave del dict "zones" (nessuno stato
    # condiviso tra thread): più zone in parallelo aspettano insieme le risposte
    # di Open-Meteo invece che una alla volta, senza rischio di mescolare i dati.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _fetch_zone(zone_id, zone):
        return build_location(
            zone["lat"], zone["lon"], zone["label"], zone["note"],
            arpal_alert=arpal_alert, region=zone.get("region", "liguria"),
            marine_points=MARINE_POINTS.get(zone_id),
        )

    with ThreadPoolExecutor(max_workers=5) as executor:
        future_to_zone = {
            executor.submit(_fetch_zone, zone_id, zone): (zone_id, zone)
            for zone_id, zone in CITY_ZONES.items()
        }
        for future in as_completed(future_to_zone):
            zone_id, zone = future_to_zone[future]
            print(f"[zone] {zone['label']}")
            try:
                fresh_zone = future.result()
                validation_error = validate_zone_data(fresh_zone, zone_id)
                if validation_error:
                    raise ValueError(validation_error)
                zones[zone_id] = fresh_zone
            except Exception as e:
                print(f"[zone] {zone['label']}: fetch fallito ({e})")
                previous_zone = prev_zones.get(zone_id)
                previous_error = validate_zone_data(previous_zone, zone_id) if previous_zone else "zona precedente assente"
                if previous_zone and not previous_error:
                    print(f"[zone] {zone['label']}: riuso l'ultima versione pubblicata")
                    zones[zone_id] = previous_zone
                else:
                    print(f"[zone] {zone['label']}: nessuna versione valida da riusare ({previous_error})")

    scores = [(zone.get("current") or {}).get("score", 0) for zone in zones.values()]
    zone_payload = {
        "zones": zones,
        "differenze_significative": max(scores) - min(scores) >= 1 if scores else False,
        "score_spread": round(max(scores) - min(scores), 1) if scores else 0,
        "nota": "Previsioni calcolate sulle coordinate delle singole zone.",
    }
    try:
        from multi_model import fetch_and_compare_days
        general["model_comparison"] = fetch_and_compare_days()
    except Exception as e:
        print(f"[multi_model] Confronto non disponibile: {e}")
        general["model_comparison"] = {
            day: {"available": False, "note": "Confronto multi-modello temporaneamente non disponibile."}
            for day in ("oggi", "domani", "dopodomani")
        }
    build_full_site_json(general, zone_payload, None, "docs/site_data.json")
    print("docs/site_data.json rigenerato")


if __name__ == "__main__":
    main()
