# api_builder.py
"""
Costruisce output JSON strutturati per il frontend del sito, a partire
dagli oggetti già prodotti dal motore MeteoBot (engine.run_pipeline,
logic.assess_phenomena_risks). Non fa NESSUN nuovo calcolo meteorologico:
riorganizza dati già esistenti in una forma consumabile da un frontend.
"""

import json
import math
import os
import re
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, Any, List, Optional

from config import CITY_ZONES, REGION_ALERT_SOURCES


# Sottoinsieme di params mostrato nella sezione "tecnica" del sito.
_TECHNICAL_FIELDS = [
    "SBCAPE", "MUCAPE", "CIN", "LI", "shear_0_6", "srh_0_3",
    "PWAT", "SCP", "STP", "KI", "TT", "DCAPE",
    "marine_storm_score", "marine_storm_sector", "marine_storm_trigger",
    "marine_point_count",
    "thetae_850hPa", "thetaw_850hPa",
    "thermal_advection_500hPa_K_h",
    "vertical_velocity_700hPa_hpa_h", "geopotential_1_5PVU_m",
]
_ROME = ZoneInfo("Europe/Rome")
_VALID_WMO_CODES = {
    0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67,
    71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99,
}
_REQUIRED_HOURLY_FIELDS = ("T", "RH", "wind", "precip", "cloud", "wmo_code")
_REQUIRED_DAY_KEYS = ("oggi", "domani", "dopodomani", "giorno4", "giorno5")


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_bulletin_data(
    day: Dict[str, Any],
    context: str,
    min_hourly_entries: int = 24,
) -> Optional[str]:
    """Valida il contratto dei dati richiesto dal selettore del sito."""
    if not isinstance(day, dict):
        return f"giornata mancante: {context}"
    current = day.get("current")
    if (
        not isinstance(current, dict)
        or not _is_finite_number(current.get("temp_c"))
        or not _is_finite_number(current.get("wmo_code"))
        or current["wmo_code"] not in _VALID_WMO_CODES
    ):
        return f"situazione attuale incompleta in {context}"
    if not isinstance(day.get("risk_panel"), dict):
        return f"rischi mancanti in {context}"

    hourly = day.get("hourly")
    if not isinstance(hourly, list) or len(hourly) < min_hourly_entries:
        return f"serie oraria incompleta in {context}"
    seen_times = set()
    for index, hour in enumerate(hourly, start=1):
        if not isinstance(hour, dict):
            return f"ora {index} non valida in {context}"
        for field in _REQUIRED_HOURLY_FIELDS:
            value = hour.get(field)
            if not _is_finite_number(value):
                return f"{field} mancante o non numerico in {context}, ora {index}"
        time_value = hour.get("time")
        if not isinstance(time_value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_value):
            return f"orario non valido in {context}, ora {index}"
        if time_value in seen_times:
            return f"orari duplicati in {context}"
        seen_times.add(time_value)
        if hour["wmo_code"] not in _VALID_WMO_CODES:
            return f"codice meteo non riconosciuto in {context}, ora {index}"
        if (
            hour["RH"] < 0 or hour["RH"] > 100
            or hour["cloud"] < 0 or hour["cloud"] > 100
            or hour["precip"] < 0 or hour["wind"] < 0
        ):
            return f"valore fuori scala in {context}, ora {index}"
        if hour["precip"] >= 1 and hour["wmo_code"] == 0:
            return f"pioggia incompatibile con cielo sereno in {context}, ora {index}"
    return None


def validate_zone_data(zone: Dict[str, Any], zone_id: str) -> Optional[str]:
    if not isinstance(zone, dict) or not isinstance(zone.get("days"), dict):
        return f"giornate mancanti per {zone_id}"
    for day_key in _REQUIRED_DAY_KEYS:
        minimum = 12 if day_key == "giorno5" else 24
        error = validate_bulletin_data(zone["days"].get(day_key), f"{zone_id}/{day_key}", minimum)
        if error:
            return error
    return None


def validate_site_data(forecast: Dict[str, Any], zone_results: Optional[Dict[str, Any]]) -> Optional[str]:
    """Rifiuta payload incompleti prima che possano sostituire i dati pubblicati."""
    if not isinstance(forecast, dict):
        return "previsione generale mancante"
    if not isinstance(zone_results, dict) or not isinstance(zone_results.get("zones"), dict):
        return "zone mancanti"

    general_error = validate_bulletin_data(forecast, "previsione generale")
    if general_error:
        return general_error

    zones = zone_results["zones"]
    missing_zones = [zone_id for zone_id in CITY_ZONES if not zones.get(zone_id)]
    if missing_zones:
        return f"zone mancanti: {', '.join(missing_zones)}"
    for zone_id in CITY_ZONES:
        error = validate_zone_data(zones[zone_id], zone_id)
        if error:
            return error
    return None


def _build_day_highlights(hourly: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """
    Timeline sintetica dei momenti più significativi della giornata, calcolata
    deterministicamente dai dati orari già disponibili (nessuna chiamata AI):
    è sempre disponibile anche quando l'analisi AI non è stata generata.
    """
    if not hourly:
        return []
    events = []
    peak_cape = max(hourly, key=lambda h: float(h.get("CAPE") or 0), default=None)
    if peak_cape and float(peak_cape.get("CAPE") or 0) >= 500:
        events.append({"time": peak_cape.get("time"), "label": f"Picco di energia convettiva (CAPE {peak_cape['CAPE']:.0f} J/kg)"})
    peak_rain = max(hourly, key=lambda h: float(h.get("precip") or 0), default=None)
    if peak_rain and float(peak_rain.get("precip") or 0) >= 1:
        events.append({"time": peak_rain.get("time"), "label": f"Massimo delle precipitazioni ({peak_rain['precip']:.1f} mm/h)"})
    peak_gust = max(hourly, key=lambda h: float(h.get("wind_gust") or 0), default=None)
    if peak_gust and float(peak_gust.get("wind_gust") or 0) >= 40:
        events.append({"time": peak_gust.get("time"), "label": f"Raffica massima prevista ({peak_gust['wind_gust']:.0f} km/h)"})
    storm_hours = [h for h in hourly if int(h.get("wmo_code") or 0) in (95, 96, 99)]
    if storm_hours:
        events.append({"time": storm_hours[0].get("time"), "label": "Inizio della finestra con rischio temporali"})
    events.sort(key=lambda e: e.get("time") or "")
    return events


def _build_insights(
    storm_mode: Optional[str],
    ffg_result: Optional[Dict[str, Any]],
    heatwave_result: Optional[Dict[str, Any]],
    model_spread: Optional[Dict[str, Any]],
    uwyo_summary: Optional[str],
    rain_evolution_text: Optional[str],
    wind_evolution_text: Optional[str],
    temp_anomaly: Optional[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """
    Raccoglie le analisi che nel vecchio bollettino Telegram/HTML erano solo
    testo (flash flood, ondata di calore, spread AROME/ICON, radiosondaggio,
    evoluzione pioggia/vento, anomalia termica in quota) e che il sito non
    mostrava ancora. Ogni voce è opzionale: appare solo se rilevante per la
    giornata.
    """
    insights: List[Dict[str, str]] = []
    if storm_mode and storm_mode not in ("n.d.", ""):
        from logic import is_intense_storm_mode
        if is_intense_storm_mode(storm_mode):
            insights.append({"label": "Modalità temporalesca", "text": storm_mode})
    if ffg_result and ffg_result.get("desc"):
        insights.append({"label": "Rischio flash flood", "text": ffg_result["desc"]})
    if heatwave_result and heatwave_result.get("severity") not in ("nessuna", None, "") and heatwave_result.get("desc"):
        insights.append({"label": "Ondata di calore", "text": heatwave_result["desc"]})
    if model_spread:
        for label, v in model_spread.items():
            nomi = {"CAPE_peak": "Energia convettiva (CAPE)", "precip_sum": "Pioggia totale", "gust_max": "Raffica massima"}
            forte = " — incertezza forte" if v.get("high") else ""
            insights.append({
                "label": f"Confronto modelli: {nomi.get(label, label)}",
                "text": f"AROME {v['AROME']}{v['unit']} vs ICON-EU {v['ICON']}{v['unit']} (differenza {v['diff']}{v['unit']}{forte})",
            })
    if uwyo_summary:
        insights.append({"label": "Radiosondaggio osservato", "text": uwyo_summary})
    if rain_evolution_text:
        insights.append({"label": "Evoluzione pioggia", "text": rain_evolution_text})
    if wind_evolution_text:
        insights.append({"label": "Evoluzione vento", "text": wind_evolution_text})
    if temp_anomaly and temp_anomaly.get("desc"):
        insights.append({"label": "Anomalia termica in quota", "text": temp_anomaly["desc"]})
    return insights


def build_bulletin_json(
    result: Dict[str, Any],
    obs: Dict[str, Any],
    hourly: List[Dict[str, Any]],
    risks: Dict[str, str],
    m_score: float,
    livello: str,
    emoji_liv: str,
    prob_pct: int,
    hazards_reali: List[str],
    hazards_potenziali: List[str],
    narrativa: Optional[str],
    day_label: str,
    date_str: str,
    model_label: str,
    arpal_alert: Optional[Dict[str, Any]] = None,
    ffg_result: Optional[Dict[str, Any]] = None,
    heatwave_result: Optional[Dict[str, Any]] = None,
    model_spread: Optional[Dict[str, Any]] = None,
    uwyo_summary: Optional[str] = None,
    rain_evolution_text: Optional[str] = None,
    wind_evolution_text: Optional[str] = None,
    temp_anomaly: Optional[Dict[str, Any]] = None,
    region: str = "liguria",
) -> Dict[str, Any]:
    """
    Riconfeziona l'output di run_pipeline() + dati collaterali già calcolati
    in build_day_message() in un JSON pensato per un frontend web.
    """
    params = result.get("params", {})
    meta = result.get("meta", {})

    technical = {
        k: params.get(k) for k in _TECHNICAL_FIELDS if params.get(k) is not None
    }

    # Serie oraria ridotta ai campi utili al frontend (niente dati tecnici
    # duplicati qui, quelli stanno in "technical" e nella sezione tecnica
    # espandibile del sito se vorrai estenderla in futuro)
    hourly_light = [
        {
            "time": h.get("time"),
            "T": h.get("T"),
            "RH": h.get("RH"),
            "wind": h.get("wind"),
            "wind_dir": h.get("wind_dir"),
            "wind_gust": h.get("wind_gust"),
            "precip": h.get("precip"),
            "precip_cum": h.get("precip_cum"),
            "cloud": h.get("cloud"),
            "cloud_low": h.get("cloud_low"),
            "cloud_mid": h.get("cloud_mid"),
            "cloud_high": h.get("cloud_high"),
            **{
                f"temperature_{level}": h.get(f"temperature_{level}")
                for level in ("1000hPa", "925hPa", "850hPa", "700hPa",
                              "600hPa", "500hPa", "400hPa", "300hPa")
            },
            "SBCAPE": h.get("SBCAPE", h.get("CAPE")),
            "MUCAPE": h.get("MUCAPE"),
            "CIN": h.get("CIN"),
            "LI": h.get("LI"),
            "shear": h.get("shear"),
            "shear_0_1": h.get("shear_0_1"),
            "shear_0_3": h.get("shear_0_3"),
            "SRH": h.get("SRH"),
            "srh_0_1": h.get("srh_0_1"),
            "PWAT": h.get("PWAT"),
            "DCAPE": h.get("DCAPE"),
            "STP": h.get("STP"),
            "KI": h.get("KI"),
            "TT": h.get("TT"),
            "SCP": h.get("SCP"),
            "wmo_code": h.get("wmo_code"),
        }
        for h in (hourly or [])[:24]
    ]

    # Per "oggi" la scheda "situazione attuale" deve mostrare l'ora corrente,
    # non la prima riga della tabella oraria (che è sempre 00:00): altrimenti
    # a mezzogiorno mostrerebbe ancora la temperatura di mezzanotte.
    first_hour = {}
    if day_label.strip().upper() == "OGGI":
        now_hour_key = datetime.now(_ROME).strftime("%H:00")
        first_hour = next((h for h in hourly_light if h.get("time") == now_hour_key and h.get("T") is not None), {})
    if not first_hour:
        first_hour = next((h for h in hourly_light if h.get("T") is not None), {})
    current_temp = first_hour.get("T", obs.get("temp_c"))
    current_wind = first_hour.get("wind", obs.get("wind_speed_kmh"))
    current_gust = first_hour.get("wind_gust", obs.get("wind_gust_kmh"))
    current_precip = first_hour.get("precip", obs.get("precip_rate_mm_h", 0))

    snapshot = {
        "score": m_score,
        "wind_gust_kmh": float(obs.get("wind_gust_kmh", 0) or 0),
        "rain_peak": max((h.get("precip") or 0) for h in (hourly or [])) if hourly else 0.0,
    }

    # fetch_arpal_alert() legge SOLO il portale ARPAL Liguria: usare quel dato
    # per zone non liguri (es. Aulla, Marina di Carrara → Toscana/ARPAT)
    # mostrerebbe l'ente sbagliato. La lettura automatica ARPAL si applica
    # SOLO quando la zona è effettivamente in Liguria.
    region_info = REGION_ALERT_SOURCES.get(region, REGION_ALERT_SOURCES["liguria"])
    usa_dato_arpal = region == "liguria" and arpal_alert and arpal_alert.get("ok")

    if usa_dato_arpal:
        official_alert = {
            "status": arpal_alert.get("title") or "Nessuna Allerta",
            "level": arpal_alert.get("level"),
            "risk_types": arpal_alert.get("risk_types"),
            "message_datetime": arpal_alert.get("message_datetime"),
            "source": region_info["source"],
            "url": arpal_alert.get("source_url") or region_info["url"],
            "note": "Rilevato automaticamente dal portale ufficiale ARPAL.",
        }
    elif region == "liguria":
        official_alert = {
            "status": "da verificare sul portale ufficiale",
            "level": None,
            "source": region_info["source"],
            "url": region_info["url"],
            "note": "Lettura automatica non disponibile in questo momento.",
        }
    else:
        official_alert = {
            "status": "da verificare sul portale ufficiale",
            "level": None,
            "source": region_info["source"],
            "url": region_info["url"],
            "note": "Questa zona è di competenza ARPAT (Toscana): lettura automatica non ancora integrata per quest'area.",
        }

    return {
        "official_alert": official_alert,
        "meta": {
                "location": "La Spezia",
                "area_label": "Quadro generale della città",
                "reference_point": obs.get("location", "La Spezia"),
            "day_label": day_label,
            "date": date_str,
            "model": model_label,
            "generated_at": datetime.now(_ROME).isoformat(),
            "timezone": "Europe/Rome",
            "source": obs.get("source", model_label),
        },
        "current": {
            "temp_c": current_temp,
            "temp_max_c": obs.get("temp_max_c"),
            "temp_min_c": obs.get("temp_min_c"),
            "apparent_temperature": obs.get("apparent_temperature", obs.get("heat_index")),
            "wind_kmh": current_wind,
            "wind_gust_kmh": current_gust,
            "precip_rate_mm_h": current_precip,
            "cloud_pct": first_hour.get("cloud"),
            "cloud_low_pct": first_hour.get("cloud_low"),
            "cloud_mid_pct": first_hour.get("cloud_mid"),
            "cloud_high_pct": first_hour.get("cloud_high"),
            "wmo_code": first_hour.get("wmo_code", obs.get("wmo_code", 0)),
            # Condizione più severa prevista nelle prossime ore, per distinguere
            # "adesso" da "punta attesa" e non dare l'impressione di un errore
            # quando ora è sereno ma nel pomeriggio è previsto un temporale.
            "wmo_peak_code": max((h.get("wmo_code") or 0 for h in hourly_light), default=0),
            "alert_level": official_alert.get("level"),
            "alert_source": "ARPAL" if official_alert.get("level") else None,
            "model_alert_level": meta.get("alert_level", "verde"),
            "model_alert_emoji": meta.get("alert_emoji", "🟢"),
            "livello_attenzione": livello,
            "livello_emoji": emoji_liv,
            "score": m_score,
            "score_scale": 5,
        },
        "risk_panel": risks,
        "hourly": hourly_light,
        "technical": technical,
        "hazards": {
            "reali": hazards_reali,
            "potenziali": hazards_potenziali,
        },
        "summary": result.get("section1", ""),
        "highlights": _build_day_highlights(hourly_light),
        "insights": _build_insights(
            meta.get("mode"), ffg_result, heatwave_result, model_spread,
            uwyo_summary, rain_evolution_text, wind_evolution_text, temp_anomaly,
        ),
        "technical_analysis": None,
        "hazard_probability_pct": prob_pct,
        "ai_analysis": narrativa,
        "model_comparison": None,  # riempito da run_previsioni_new.py con multi_model.fetch_and_compare()
        "_snapshot": snapshot,  # uso interno per il confronto storico, il frontend lo ignora
    }


def build_full_site_json(
    forecast: Dict[str, Any],
    zone_results: Optional[Dict[str, Any]],
    diff_precedente: Optional[List[str]],
    path: str = "docs/site_data.json",
) -> Dict[str, Any]:
    """
    Assembla il JSON finale che il sito consuma via fetch().
    Rimuove la chiave interna "_snapshot" prima di scrivere su disco.
    """
    validation_error = validate_site_data(forecast, zone_results)
    if validation_error:
        raise ValueError(f"Payload sito non pubblicato: {validation_error}")

    forecast_clean = {k: v for k, v in forecast.items() if k != "_snapshot"}

    payload = {
        "city": "La Spezia",
        "generated_at": datetime.now(_ROME).isoformat(),
        "timezone": "Europe/Rome",
        "forecast": forecast_clean,
        "areas": zone_results or {},
        "changes_since_last": diff_precedente,
    }

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    directory = os.path.dirname(path) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".site_data_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    except Exception:
        os.unlink(temp_path)
        raise

    return payload