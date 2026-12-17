"""
Automated Weather & News Briefing Agent (GitHub Actions Ready).

Headless single-run pipeline that:
1. Resolves geographic coordinates from environment configuration (or Open-Meteo Geocoding).
2. Fetches real-time weather and 3-day forecast from Open-Meteo.
3. Fetches Top 2 International News and Top 2 Indian News using separate API keys.
4. Builds a high-contrast, table-based HTML email (zero emojis) and sends it via Gmail SMTP.
"""

from __future__ import annotations

import html
import logging
import math
import os
import re
import smtplib
import ssl
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Optional

import requests
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Constants & Configuration
# ---------------------------------------------------------------------------

OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

NEWS_PROVIDER_CONFIGS: dict[str, dict[str, str]] = {
    "newsapi": {
        "top_headlines_url": "https://newsapi.org/v2/top-headlines",
        "everything_url": "https://newsapi.org/v2/everything",
    },
    "gnews": {
        "top_headlines_url": "https://gnews.io/api/v4/top-headlines",
    },
    "newsdata": {
        "top_headlines_url": "https://newsdata.io/api/1/latest",
    },
}

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
HTTP_TIMEOUT_SECONDS = 15
TOP_NEWS_COUNT = 2

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

# Emoji/symbol ranges stripped to keep workplace/academic email templates emoji-free.
EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000026FF"
    "\U00002700-\U000027BF"
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)

WMO_WEATHER_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


# ---------------------------------------------------------------------------
# Logging Setup (Stdout for GitHub Actions, Never Logs Secrets)
# ---------------------------------------------------------------------------

def configure_logging() -> logging.Logger:
    """Configure clean stdout logging suitable for GitHub Actions workflows."""
    logger = logging.getLogger("weather_news_agent")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    return logger


LOGGER = configure_logging()


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class LocationInfo:
    """Validated geographical location."""

    name: str
    latitude: float
    longitude: float
    timezone: str = "auto"

    def formatted_coords(self) -> str:
        return f"{self.latitude:.4f}, {self.longitude:.4f}"


@dataclass
class DailyForecastItem:
    """Single day forecast summary from Open-Meteo."""

    date: str
    condition: str
    temp_min_c: Optional[float]
    temp_max_c: Optional[float]
    rain_probability_max: Optional[int]
    precipitation_sum_mm: Optional[float]
    wind_speed_max_kmh: Optional[float]
    sunrise: Optional[str]
    sunset: Optional[str]


@dataclass
class WeatherReport:
    """Validated weather snapshot and forecast for a location."""

    location: LocationInfo
    fetched_at: datetime
    timezone_name: str
    current_time: str
    temperature_c: float
    feels_like_c: Optional[float]
    humidity_pct: Optional[float]
    rain_probability_pct: Optional[int]
    peak_rain_probability_12h_pct: Optional[int]
    precipitation_mm: Optional[float]
    wind_speed_kmh: Optional[float]
    wind_gusts_kmh: Optional[float]
    weather_code: Optional[int]
    condition_description: str
    sunrise: Optional[str]
    sunset: Optional[str]
    daily_forecast: list[DailyForecastItem] = field(default_factory=list)


@dataclass
class NewsArticle:
    """Normalized news article for International or Indian news."""

    title: str
    source: str
    published_at: str
    url: str
    description: str = ""


@dataclass
class AgentConfig:
    """Validated runtime configuration loaded from environment variables."""

    location: LocationInfo
    international_news_api_key: str
    indian_news_api_key: str
    international_news_provider: str
    indian_news_provider: str
    sender_email: str
    gmail_app_password: str
    receiver_emails: list[str]


# ---------------------------------------------------------------------------
# Validation & Formatting Helpers
# ---------------------------------------------------------------------------

def sanitize_no_emojis(text: str) -> str:
    """Remove emojis/pictographs from text to keep emails strictly professional."""
    cleaned = EMOJI_PATTERN.sub("", text)
    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() if line.strip() else "" for line in cleaned.splitlines()]
    return "\n".join(lines).strip()


def validate_coordinates(lat_raw: Any, lon_raw: Any) -> tuple[bool, Optional[float], Optional[float], str]:
    """Validate latitude (-90..90) and longitude (-180..180)."""
    try:
        lat = float(str(lat_raw).strip())
        lon = float(str(lon_raw).strip())
    except (TypeError, ValueError):
        return False, None, None, "Coordinates must be valid numeric decimal values."

    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False, None, None, "Coordinates must be finite numbers."
    if lat < -90.0 or lat > 90.0:
        return False, None, None, f"Latitude {lat} is out of range (-90 to 90)."
    if lon < -180.0 or lon > 180.0:
        return False, None, None, f"Longitude {lon} is out of range (-180 to 180)."

    return True, round(lat, 6), round(lon, 6), ""


def validate_email(email: str) -> bool:
    """Validate a single email address format."""
    return bool(EMAIL_REGEX.match(email.strip()))


def parse_receiver_emails(raw_input: str) -> tuple[list[str], list[str]]:
    """Parse comma-separated receiver emails into (valid_unique_emails, invalid_entries)."""
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()

    for token in raw_input.split(","):
        candidate = token.strip()
        if not candidate:
            continue
        if validate_email(candidate):
            normalized = candidate.lower()
            if normalized not in seen:
                seen.add(normalized)
                valid.append(candidate)
        else:
            invalid.append(candidate)

    return valid, invalid


def format_optional(value: Optional[Any], suffix: str = "", default: str = "Not available") -> str:
    """Format an optional metric cleanly."""
    if value is None:
        return default
    if isinstance(value, float):
        return f"{value:.1f}{suffix}"
    return f"{value}{suffix}"


def format_iso_clock(iso_str: Optional[str]) -> str:
    """Format ISO-8601 timestamp cleanly."""
    if not iso_str:
        return "Not available"
    cleaned = iso_str.strip()
    if "T" in cleaned:
        date_part, time_part = cleaned.split("T", 1)
        return f"{date_part} {time_part[:5]}"
    return cleaned


def resolve_news_provider(
    explicit_provider: str,
    api_key: str,
    default_provider: str = "newsapi",
) -> str:
    """Determine which news provider to use, auto-detecting NewsData pub_ keys if unset."""
    provider = explicit_provider.strip().lower()
    if provider:
        if provider not in NEWS_PROVIDER_CONFIGS:
            supported = ", ".join(sorted(NEWS_PROVIDER_CONFIGS.keys()))
            raise ValueError(f"Unsupported news provider '{provider}'. Supported: {supported}")
        return provider
    if api_key.startswith("pub_"):
        return "newsdata"
    return default_provider


# ---------------------------------------------------------------------------
# Location Resolution & Configuration Loading
# ---------------------------------------------------------------------------

def geocode_location_name(query: str) -> LocationInfo:
    """Resolve a location name to exact coordinates using Open-Meteo Geocoding API."""
    cleaned_query = query.strip()
    if not cleaned_query:
        raise ValueError("Location name cannot be empty.")

    params = {"name": cleaned_query, "count": 1, "language": "en", "format": "json"}
    try:
        response = requests.get(OPEN_METEO_GEOCODING_URL, params=params, timeout=HTTP_TIMEOUT_SECONDS)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(f"Geocoding request failed: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError("Geocoding service returned invalid JSON.") from exc

    results = payload.get("results") or []
    if not results:
        raise ValueError(f"No matching location found for DEFAULT_LOCATION_NAME='{cleaned_query}'.")

    top = results[0]
    ok, lat, lon, err = validate_coordinates(top.get("latitude"), top.get("longitude"))
    if not ok or lat is None or lon is None:
        raise RuntimeError(f"Geocoding returned invalid coordinates: {err}")

    parts = [
        str(top.get("name", "")).strip(),
        str(top.get("admin1", "")).strip(),
        str(top.get("country", "")).strip(),
    ]
    display_name = ", ".join(p for p in parts if p) or cleaned_query
    return LocationInfo(
        name=display_name,
        latitude=lat,
        longitude=lon,
        timezone=str(top.get("timezone", "auto")),
    )


def load_config_from_env() -> AgentConfig:
    """Load and validate all required environment variables for automated execution."""
    load_dotenv(override=False)

    missing: list[str] = []

    lat_raw = os.getenv("DEFAULT_LATITUDE", "").strip()
    lon_raw = os.getenv("DEFAULT_LONGITUDE", "").strip()
    loc_name_raw = os.getenv("DEFAULT_LOCATION_NAME", "").strip()

    if lat_raw and lon_raw:
        ok, lat, lon, err = validate_coordinates(lat_raw, lon_raw)
        if not ok or lat is None or lon is None:
            raise ValueError(f"Invalid coordinates in environment: {err}")
        location = LocationInfo(
            name=loc_name_raw or f"Coordinates ({lat:.4f}, {lon:.4f})",
            latitude=lat,
            longitude=lon,
        )
    elif loc_name_raw:
        location = geocode_location_name(loc_name_raw)
    else:
        raise ValueError(
            "Location is not configured. Set DEFAULT_LATITUDE and DEFAULT_LONGITUDE "
            "(or DEFAULT_LOCATION_NAME) in environment variables / GitHub Secrets."
        )

    intl_key = os.getenv("INTERNATIONAL_NEWS_API_KEY", "").strip()
    india_key = os.getenv("INDIAN_NEWS_API_KEY", "").strip()
    sender_email = os.getenv("GMAIL_SENDER_EMAIL", "").strip()
    app_password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    raw_receivers = os.getenv("GMAIL_RECEIVER_EMAILS", "").strip()

    if not intl_key:
        missing.append("INTERNATIONAL_NEWS_API_KEY")
    if not india_key:
        missing.append("INDIAN_NEWS_API_KEY")
    if not sender_email:
        missing.append("GMAIL_SENDER_EMAIL")
    if not app_password:
        missing.append("GMAIL_APP_PASSWORD")
    if not raw_receivers:
        missing.append("GMAIL_RECEIVER_EMAILS")

    if missing:
        raise ValueError(f"Missing required environment variable(s): {', '.join(missing)}")

    if not validate_email(sender_email):
        raise ValueError("GMAIL_SENDER_EMAIL is not a valid email address.")

    valid_receivers, invalid_receivers = parse_receiver_emails(raw_receivers)
    if invalid_receivers:
        LOGGER.warning("Ignoring invalid receiver email(s): %s", ", ".join(invalid_receivers))
    if not valid_receivers:
        raise ValueError("No valid email addresses found in GMAIL_RECEIVER_EMAILS.")

    default_provider = os.getenv("NEWS_PROVIDER", "").strip()
    intl_provider = resolve_news_provider(
        os.getenv("INTERNATIONAL_NEWS_PROVIDER", default_provider),
        intl_key,
        default_provider="gnews",
    )
    india_provider = resolve_news_provider(
        os.getenv("INDIAN_NEWS_PROVIDER", default_provider),
        india_key,
        default_provider="newsdata",
    )

    return AgentConfig(
        location=location,
        international_news_api_key=intl_key,
        indian_news_api_key=india_key,
        international_news_provider=intl_provider,
        indian_news_provider=india_provider,
        sender_email=sender_email,
        gmail_app_password=app_password,
        receiver_emails=valid_receivers,
    )


# ---------------------------------------------------------------------------
# Open-Meteo Weather Client
# ---------------------------------------------------------------------------

def describe_wmo_code(code: Optional[int]) -> str:
    """Translate a WMO weather code into a readable description."""
    if code is None:
        return "Condition unavailable"
    return WMO_WEATHER_CODES.get(code, f"Weather code {code}")


def _safe_index_get(seq: Any, idx: int) -> Optional[Any]:
    if isinstance(seq, list) and 0 <= idx < len(seq):
        return seq[idx]
    return None


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def fetch_weather_data(location: LocationInfo) -> WeatherReport:
    """Fetch and validate live weather and forecast data from Open-Meteo."""
    params = {
        "latitude": location.latitude,
        "longitude": location.longitude,
        "current": ",".join([
            "temperature_2m",
            "relative_humidity_2m",
            "apparent_temperature",
            "precipitation",
            "weather_code",
            "wind_speed_10m",
            "wind_gusts_10m",
        ]),
        "hourly": "precipitation_probability",
        "daily": ",".join([
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "sunrise",
            "sunset",
            "precipitation_sum",
            "precipitation_probability_max",
            "wind_speed_10m_max",
        ]),
        "timezone": "auto",
        "forecast_days": 3,
        "forecast_hours": 12,
    }

    try:
        response = requests.get(OPEN_METEO_FORECAST_URL, params=params, timeout=HTTP_TIMEOUT_SECONDS)
        response.raise_for_status()
        raw = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(f"Open-Meteo weather request failed: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError("Open-Meteo returned invalid JSON.") from exc

    if raw.get("error"):
        raise RuntimeError(f"Open-Meteo error: {raw.get('reason', 'Unknown error')}")

    current = raw.get("current")
    if not isinstance(current, dict) or current.get("temperature_2m") is None:
        raise RuntimeError("Open-Meteo response missing current weather fields.")

    temp_c = _safe_float(current.get("temperature_2m"))
    if temp_c is None:
        raise RuntimeError("Invalid current temperature in Open-Meteo response.")

    current_time = str(current.get("time", ""))
    hourly = raw.get("hourly") or {}
    h_times = hourly.get("time") or []
    h_rain_probs = hourly.get("precipitation_probability") or []

    current_hour_prefix = current_time[:13] if len(current_time) >= 13 else ""
    current_rain_prob: Optional[int] = None
    next_12h_probs: list[int] = []

    for idx, t_str in enumerate(h_times):
        prob = _safe_int(_safe_index_get(h_rain_probs, idx))
        if current_hour_prefix and str(t_str).startswith(current_hour_prefix) and current_rain_prob is None:
            current_rain_prob = prob
        if idx < 12 and prob is not None:
            next_12h_probs.append(prob)

    if current_rain_prob is None and h_rain_probs:
        current_rain_prob = _safe_int(_safe_index_get(h_rain_probs, 0))
    peak_rain_12h = max(next_12h_probs) if next_12h_probs else current_rain_prob

    daily = raw.get("daily") or {}
    d_dates = daily.get("time") or []
    d_codes = daily.get("weather_code") or []
    d_tmax = daily.get("temperature_2m_max") or []
    d_tmin = daily.get("temperature_2m_min") or []
    d_sunrise = daily.get("sunrise") or []
    d_sunset = daily.get("sunset") or []
    d_psum = daily.get("precipitation_sum") or []
    d_pprob = daily.get("precipitation_probability_max") or []
    d_wind = daily.get("wind_speed_10m_max") or []

    daily_forecast: list[DailyForecastItem] = []
    for idx, d_str in enumerate(d_dates):
        d_code = _safe_int(_safe_index_get(d_codes, idx))
        daily_forecast.append(
            DailyForecastItem(
                date=str(d_str),
                condition=describe_wmo_code(d_code),
                temp_min_c=_safe_float(_safe_index_get(d_tmin, idx)),
                temp_max_c=_safe_float(_safe_index_get(d_tmax, idx)),
                rain_probability_max=_safe_int(_safe_index_get(d_pprob, idx)),
                precipitation_sum_mm=_safe_float(_safe_index_get(d_psum, idx)),
                wind_speed_max_kmh=_safe_float(_safe_index_get(d_wind, idx)),
                sunrise=_safe_index_get(d_sunrise, idx),
                sunset=_safe_index_get(d_sunset, idx),
            )
        )

    weather_code = _safe_int(current.get("weather_code"))
    return WeatherReport(
        location=location,
        fetched_at=datetime.now(timezone.utc),
        timezone_name=str(raw.get("timezone", location.timezone or "UTC")),
        current_time=current_time,
        temperature_c=temp_c,
        feels_like_c=_safe_float(current.get("apparent_temperature")),
        humidity_pct=_safe_float(current.get("relative_humidity_2m")),
        rain_probability_pct=current_rain_prob,
        peak_rain_probability_12h_pct=peak_rain_12h,
        precipitation_mm=_safe_float(current.get("precipitation")),
        wind_speed_kmh=_safe_float(current.get("wind_speed_10m")),
        wind_gusts_kmh=_safe_float(current.get("wind_gusts_10m")),
        weather_code=weather_code,
        condition_description=describe_wmo_code(weather_code),
        sunrise=daily_forecast[0].sunrise if daily_forecast else None,
        sunset=daily_forecast[0].sunset if daily_forecast else None,
        daily_forecast=daily_forecast,
    )


# ---------------------------------------------------------------------------
# News Client (International & Indian Top 2 News with Separate API Keys)
# ---------------------------------------------------------------------------

def _normalize_news_items(raw_items: list[dict[str, Any]], provider: str, limit: int) -> list[NewsArticle]:
    """Normalize provider-specific article payloads into NewsArticle objects."""
    articles: list[NewsArticle] = []
    for item in raw_items:
        title = sanitize_no_emojis(str(item.get("title") or "").strip())
        if not title or title == "[Removed]":
            continue

        if provider == "newsdata":
            source_name = str(item.get("source_name") or item.get("source_id") or "Unknown Source").strip()
            published = str(item.get("pubDate") or "")
            url = str(item.get("link") or "").strip()
            desc = sanitize_no_emojis(str(item.get("description") or "").strip())
        else:
            source_obj = item.get("source")
            source_name = (
                str(source_obj.get("name") or "Unknown Source").strip()
                if isinstance(source_obj, dict)
                else str(source_obj or "Unknown Source").strip()
            )
            published = str(item.get("publishedAt") or "")
            url = str(item.get("url") or "").strip()
            desc = sanitize_no_emojis(str(item.get("description") or "").strip())

        articles.append(
            NewsArticle(
                title=title,
                source=sanitize_no_emojis(source_name),
                published_at=format_iso_clock(published),
                url=url,
                description=desc[:240] + ("..." if len(desc) > 240 else ""),
            )
        )
        if len(articles) >= limit:
            break

    return articles


def _redact_secrets(text: str) -> str:
    """Redact API keys from URLs or exception messages before logging."""
    return re.sub(r"(apikey=)[^&\s'\"]+", r"\1***", text, flags=re.IGNORECASE)


def _perform_news_get(url: str, params: dict[str, Any], headers: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Execute HTTP GET for a news API and validate JSON payload."""
    try:
        response = requests.get(url, params=params, headers=headers or {}, timeout=HTTP_TIMEOUT_SECONDS)
        payload = response.json() if response.content else {}
    except requests.RequestException as exc:
        raise RuntimeError(f"News API network error: {_redact_secrets(str(exc))}") from exc
    except ValueError as exc:
        raise RuntimeError("News API returned invalid JSON.") from exc

    if response.status_code >= 400:
        msg = payload.get("message") or payload.get("errors") or payload.get("results") or response.reason
        raise RuntimeError(f"News API HTTP {response.status_code}: {_redact_secrets(str(msg))}")

    if payload.get("status") == "error":
        raise RuntimeError(f"News API error: {_redact_secrets(str(payload.get('message') or payload.get('results')))}")

    return payload


def fetch_top_news(
    scope: str,
    api_key: str,
    provider: str,
    limit: int = TOP_NEWS_COUNT,
) -> list[NewsArticle]:
    """
    Fetch top N news stories for either 'international' or 'india' using the given API key.

    Supports 'newsapi', 'gnews', and 'newsdata' uniformly.
    """
    if scope not in ("international", "india"):
        raise ValueError(f"Invalid news scope: {scope}")
    if not api_key.strip():
        raise ValueError(f"Missing API key for {scope} news.")

    if provider == "newsapi":
        headers = {"X-Api-Key": api_key.strip()}
        if scope == "international":
            payload = _perform_news_get(
                NEWS_PROVIDER_CONFIGS["newsapi"]["top_headlines_url"],
                params={"language": "en", "pageSize": limit + 3},
                headers=headers,
            )
            articles = _normalize_news_items(payload.get("articles") or [], provider, limit)
        else:
            payload = _perform_news_get(
                NEWS_PROVIDER_CONFIGS["newsapi"]["top_headlines_url"],
                params={"country": "in", "pageSize": limit + 3},
                headers=headers,
            )
            articles = _normalize_news_items(payload.get("articles") or [], provider, limit)
            # Fallback to 'everything' with q=India when top-headlines?country=in returns empty.
            if not articles:
                fallback_payload = _perform_news_get(
                    NEWS_PROVIDER_CONFIGS["newsapi"]["everything_url"],
                    params={"q": "India", "language": "en", "sortBy": "publishedAt", "pageSize": limit + 3},
                    headers=headers,
                )
                articles = _normalize_news_items(fallback_payload.get("articles") or [], provider, limit)
        return articles

    if provider == "gnews":
        params: dict[str, Any] = {
            "lang": "en",
            "max": limit,
            "apikey": api_key.strip(),
        }
        if scope == "international":
            params["category"] = "world"
        else:
            params["country"] = "in"
        payload = _perform_news_get(NEWS_PROVIDER_CONFIGS["gnews"]["top_headlines_url"], params=params)
        return _normalize_news_items(payload.get("articles") or [], provider, limit)

    if provider == "newsdata":
        params = {
            "language": "en",
            "size": limit,
            "apikey": api_key.strip(),
        }
        if scope == "india":
            params["country"] = "in"
        payload = _perform_news_get(NEWS_PROVIDER_CONFIGS["newsdata"]["top_headlines_url"], params=params)
        return _normalize_news_items(payload.get("results") or [], provider, limit)

    raise ValueError(f"Unsupported news provider: {provider}")


# ---------------------------------------------------------------------------
# Professional Email Template & Gmail SMTP Sender
# ---------------------------------------------------------------------------

def build_email_subject(report: WeatherReport) -> str:
    """Create a concise, emoji-free professional email subject."""
    date_label = report.fetched_at.strftime("%Y-%m-%d")
    raw_subject = (
        f"Daily Weather & News Briefing: {report.location.name} | "
        f"{report.temperature_c:.1f} C, {report.condition_description} ({date_label})"
    )
    return sanitize_no_emojis(raw_subject)


def _format_news_plain_text(heading: str, articles: list[NewsArticle]) -> list[str]:
    lines = [heading]
    if not articles:
        lines.append("- No articles available at this time.")
        return lines

    for idx, art in enumerate(articles, start=1):
        lines.append(f"{idx}. {art.title}")
        lines.append(f"   Source: {art.source} | Published: {art.published_at}")
        if art.description:
            lines.append(f"   Summary: {art.description}")
        if art.url:
            lines.append(f"   Link: {art.url}")
    return lines


def render_email_plain_text(
    report: WeatherReport,
    intl_news: list[NewsArticle],
    india_news: list[NewsArticle],
) -> str:
    """Render a clean plain-text email body (zero emojis)."""
    lines = [
        "DAILY WEATHER & NEWS BRIEFING",
        f"Report Generated (UTC): {report.fetched_at.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        "",
        "LOCATION INFORMATION",
        f"Location: {report.location.name}",
        f"Coordinates: {report.location.formatted_coords()}",
        f"Timezone: {report.timezone_name}",
        "",
        "CURRENT WEATHER SUMMARY",
        f"Condition: {report.condition_description}",
        f"Temperature: {report.temperature_c:.1f} C",
        f"Feels Like: {format_optional(report.feels_like_c, ' C')}",
        f"Humidity: {format_optional(report.humidity_pct, '%')}",
        f"Current Rain Probability: {format_optional(report.rain_probability_pct, '%')}",
        f"Peak Rain Probability (12h): {format_optional(report.peak_rain_probability_12h_pct, '%')}",
        f"Precipitation: {format_optional(report.precipitation_mm, ' mm')}",
        f"Wind Speed: {format_optional(report.wind_speed_kmh, ' km/h')}",
        f"Sunrise: {format_iso_clock(report.sunrise)}",
        f"Sunset: {format_iso_clock(report.sunset)}",
        "",
        "3-DAY FORECAST OVERVIEW",
    ]
    for d in report.daily_forecast:
        lines.append(
            f"- {d.date}: {d.condition} | "
            f"Min {format_optional(d.temp_min_c, ' C')} / Max {format_optional(d.temp_max_c, ' C')} | "
            f"Rain Prob {format_optional(d.rain_probability_max, '%')} | "
            f"Max Wind {format_optional(d.wind_speed_max_kmh, ' km/h')}"
        )

    lines.append("")
    lines.extend(_format_news_plain_text("TOP 2 INTERNATIONAL NEWS", intl_news))
    lines.append("")
    lines.extend(_format_news_plain_text("TOP 2 INDIAN NEWS", india_news))
    lines.extend([
        "",
        "---",
        "Automated report generated via GitHub Actions using Open-Meteo and News API.",
    ])
    return sanitize_no_emojis("\n".join(lines))


def _render_news_html_rows(articles: list[NewsArticle]) -> str:
    """Render normalized news articles into clean HTML table rows."""
    if not articles:
        return (
            "<tr><td style='padding:10px 12px;background-color:#FFFFFF;color:#475569;font-size:13px;'>"
            "No articles available at this time."
            "</td></tr>"
        )

    rows: list[str] = []
    for idx, art in enumerate(articles):
        bg = "#FFFFFF" if idx % 2 == 0 else "#F8FAFC"
        title_esc = html.escape(art.title)
        source_esc = html.escape(art.source)
        pub_esc = html.escape(art.published_at)
        desc_html = (
            f"<div style='color:#334155;font-size:13px;line-height:1.5;margin-top:4px;'>"
            f"{html.escape(art.description)}</div>"
            if art.description
            else ""
        )
        link_html = (
            f"<div style='margin-top:6px;font-size:12px;'>"
            f"<a href='{html.escape(art.url, quote=True)}' style='color:#1D4ED8;text-decoration:underline;'>Read full article</a>"
            f"</div>"
            if art.url
            else ""
        )
        rows.append(
            f"<tr><td style='padding:11px 14px;background-color:{bg};border-bottom:1px solid #CBD5E1;'>"
            f"<div style='font-weight:700;color:#0F172A;font-size:14px;line-height:1.4;'>{idx + 1}. {title_esc}</div>"
            f"<div style='font-size:12px;color:#475569;margin-top:2px;'>Source: {source_esc} | Published: {pub_esc}</div>"
            f"{desc_html}{link_html}"
            f"</td></tr>"
        )
    return "\n".join(rows)


def render_email_html(
    report: WeatherReport,
    intl_news: list[NewsArticle],
    india_news: list[NewsArticle],
) -> str:
    """Render a high-contrast, table-based HTML email with zero emojis."""
    loc_name = html.escape(sanitize_no_emojis(report.location.name))
    coords = html.escape(report.location.formatted_coords())
    tz_name = html.escape(report.timezone_name)
    report_ts = html.escape(report.fetched_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
    obs_ts = html.escape(format_iso_clock(report.current_time))
    condition = html.escape(sanitize_no_emojis(report.condition_description))

    summary_rows = [
        ("Current Condition", condition),
        ("Temperature", f"{report.temperature_c:.1f} C"),
        ("Feels-Like Temperature", format_optional(report.feels_like_c, " C")),
        ("Humidity", format_optional(report.humidity_pct, "%")),
        ("Current Rain Probability", format_optional(report.rain_probability_pct, "%")),
        ("Peak Rain Probability (Next 12h)", format_optional(report.peak_rain_probability_12h_pct, "%")),
        ("Precipitation", format_optional(report.precipitation_mm, " mm")),
        ("Wind Speed", format_optional(report.wind_speed_kmh, " km/h")),
        ("Sunrise", format_iso_clock(report.sunrise)),
        ("Sunset", format_iso_clock(report.sunset)),
    ]

    weather_rows_html = []
    for idx, (label, value) in enumerate(summary_rows):
        bg = "#FFFFFF" if idx % 2 == 0 else "#F8FAFC"
        weather_rows_html.append(
            f"<tr>"
            f"<td style='padding:9px 12px;background-color:{bg};border-bottom:1px solid #CBD5E1;"
            f"font-weight:600;color:#0F172A;width:45%;font-size:14px;'>{html.escape(label)}</td>"
            f"<td style='padding:9px 12px;background-color:{bg};border-bottom:1px solid #CBD5E1;"
            f"color:#1E293B;width:55%;font-size:14px;'>{html.escape(value)}</td>"
            f"</tr>"
        )

    forecast_rows_html = []
    for idx, day in enumerate(report.daily_forecast):
        bg = "#FFFFFF" if idx % 2 == 0 else "#F8FAFC"
        temp_range = f"{format_optional(day.temp_min_c, ' C')} / {format_optional(day.temp_max_c, ' C')}"
        forecast_rows_html.append(
            f"<tr>"
            f"<td style='padding:8px 10px;background-color:{bg};border-bottom:1px solid #CBD5E1;color:#0F172A;font-size:13px;font-weight:600;'>{html.escape(day.date)}</td>"
            f"<td style='padding:8px 10px;background-color:{bg};border-bottom:1px solid #CBD5E1;color:#1E293B;font-size:13px;'>{html.escape(day.condition)}</td>"
            f"<td style='padding:8px 10px;background-color:{bg};border-bottom:1px solid #CBD5E1;color:#1E293B;font-size:13px;'>{html.escape(temp_range)}</td>"
            f"<td style='padding:8px 10px;background-color:{bg};border-bottom:1px solid #CBD5E1;color:#1E293B;font-size:13px;'>{html.escape(format_optional(day.rain_probability_max, '%'))}</td>"
            f"<td style='padding:8px 10px;background-color:{bg};border-bottom:1px solid #CBD5E1;color:#1E293B;font-size:13px;'>{html.escape(format_optional(day.wind_speed_max_kmh, ' km/h'))}</td>"
            f"</tr>"
        )

    intl_rows_html = _render_news_html_rows(intl_news)
    india_rows_html = _render_news_html_rows(india_news)

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Daily Weather and News Briefing</title>
</head>
<body style="margin:0;padding:0;background-color:#E2E8F0;font-family:Arial,Helvetica,sans-serif;color:#0F172A;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#E2E8F0;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="680" cellpadding="0" cellspacing="0" border="0" style="max-width:680px;width:100%;background-color:#FFFFFF;border:1px solid #CBD5E1;">
          <!-- Header -->
          <tr>
            <td style="background-color:#0F172A;padding:22px 24px;border-bottom:4px solid #1D4ED8;">
              <div style="font-size:11px;letter-spacing:1.2px;text-transform:uppercase;color:#93C5FD;font-weight:700;margin-bottom:6px;">
                Automated Daily Briefing
              </div>
              <div style="font-size:21px;font-weight:700;color:#FFFFFF;line-height:1.3;">
                Weather Report, International &amp; Indian News
              </div>
              <div style="font-size:13px;color:#CBD5E1;margin-top:6px;">
                Generated: {report_ts} | Observation Time: {obs_ts}
              </div>
            </td>
          </tr>

          <!-- Location Information -->
          <tr>
            <td style="padding:20px 24px 10px 24px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #CBD5E1;">
                <tr>
                  <td colspan="2" style="background-color:#1E293B;color:#FFFFFF;padding:9px 12px;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">
                    Location Information
                  </td>
                </tr>
                <tr>
                  <td style="padding:9px 12px;background-color:#F8FAFC;border-bottom:1px solid #CBD5E1;font-weight:600;width:35%;font-size:14px;">Location</td>
                  <td style="padding:9px 12px;background-color:#F8FAFC;border-bottom:1px solid #CBD5E1;width:65%;font-size:14px;">{loc_name}</td>
                </tr>
                <tr>
                  <td style="padding:9px 12px;background-color:#FFFFFF;border-bottom:1px solid #CBD5E1;font-weight:600;font-size:14px;">Coordinates</td>
                  <td style="padding:9px 12px;background-color:#FFFFFF;border-bottom:1px solid #CBD5E1;font-size:14px;">{coords}</td>
                </tr>
                <tr>
                  <td style="padding:9px 12px;background-color:#F8FAFC;font-weight:600;font-size:14px;">Timezone</td>
                  <td style="padding:9px 12px;background-color:#F8FAFC;font-size:14px;">{tz_name}</td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Weather Summary -->
          <tr>
            <td style="padding:12px 24px 10px 24px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #CBD5E1;">
                <tr>
                  <td colspan="2" style="background-color:#1E3A8A;color:#FFFFFF;padding:9px 12px;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">
                    Weather Summary
                  </td>
                </tr>
                {''.join(weather_rows_html)}
              </table>
            </td>
          </tr>

          <!-- 3-Day Forecast -->
          <tr>
            <td style="padding:12px 24px 10px 24px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #CBD5E1;">
                <tr>
                  <td colspan="5" style="background-color:#1E293B;color:#FFFFFF;padding:9px 12px;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">
                    3-Day Forecast Overview
                  </td>
                </tr>
                <tr>
                  <th align="left" style="padding:8px 10px;background-color:#E2E8F0;color:#0F172A;font-size:12px;border-bottom:1px solid #CBD5E1;">Date</th>
                  <th align="left" style="padding:8px 10px;background-color:#E2E8F0;color:#0F172A;font-size:12px;border-bottom:1px solid #CBD5E1;">Condition</th>
                  <th align="left" style="padding:8px 10px;background-color:#E2E8F0;color:#0F172A;font-size:12px;border-bottom:1px solid #CBD5E1;">Min / Max</th>
                  <th align="left" style="padding:8px 10px;background-color:#E2E8F0;color:#0F172A;font-size:12px;border-bottom:1px solid #CBD5E1;">Max Rain Prob</th>
                  <th align="left" style="padding:8px 10px;background-color:#E2E8F0;color:#0F172A;font-size:12px;border-bottom:1px solid #CBD5E1;">Max Wind</th>
                </tr>
                {''.join(forecast_rows_html)}
              </table>
            </td>
          </tr>

          <!-- Top 2 International News -->
          <tr>
            <td style="padding:12px 24px 10px 24px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #CBD5E1;">
                <tr>
                  <td style="background-color:#0F766E;color:#FFFFFF;padding:9px 12px;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">
                    Top 2 International News
                  </td>
                </tr>
                {intl_rows_html}
              </table>
            </td>
          </tr>

          <!-- Top 2 Indian News -->
          <tr>
            <td style="padding:12px 24px 20px 24px;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #CBD5E1;">
                <tr>
                  <td style="background-color:#9A3412;color:#FFFFFF;padding:9px 12px;font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:0.5px;">
                    Top 2 Indian News
                  </td>
                </tr>
                {india_rows_html}
              </table>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background-color:#F1F5F9;padding:14px 24px;border-top:1px solid #CBD5E1;font-size:12px;color:#475569;line-height:1.5;">
              <div>Weather Source: Open-Meteo Live Forecast API | News: International &amp; Indian News Feeds</div>
              <div>Automated dispatch executed via GitHub Actions.</div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return sanitize_no_emojis(html_doc)


def send_briefing_email_smtp(
    config: AgentConfig,
    report: WeatherReport,
    intl_news: list[NewsArticle],
    india_news: list[NewsArticle],
) -> None:
    """Send the weather & news briefing via Gmail SMTP (STARTTLS)."""
    subject = build_email_subject(report)
    plain_body = render_email_plain_text(report, intl_news, india_news)
    html_body = render_email_html(report, intl_news, india_news)

    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = config.sender_email
    message["To"] = ", ".join(config.receiver_emails)
    message.attach(MIMEText(plain_body, "plain", "utf-8"))
    message.attach(MIMEText(html_body, "html", "utf-8"))

    context = ssl.create_default_context()
    try:
        with smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(config.sender_email, config.gmail_app_password)
            server.sendmail(config.sender_email, config.receiver_emails, message.as_string())
    except smtplib.SMTPAuthenticationError as exc:
        raise RuntimeError(
            "Gmail SMTP authentication failed. Verify GMAIL_SENDER_EMAIL and 16-char GMAIL_APP_PASSWORD."
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise RuntimeError(f"Recipient address refused by Gmail SMTP: {exc}") from exc
    except smtplib.SMTPException as exc:
        raise RuntimeError(f"SMTP error while sending email: {exc}") from exc
    except OSError as exc:
        raise RuntimeError(f"Network error connecting to Gmail SMTP: {exc}") from exc


# ---------------------------------------------------------------------------
# Headless Workflow Entry Point
# ---------------------------------------------------------------------------

def run_pipeline() -> int:
    """Execute the complete automated Weather + Top 2 International & Indian News workflow."""
    try:
        config = load_config_from_env()
    except (ValueError, RuntimeError) as exc:
        LOGGER.error("Configuration error: %s", exc)
        return 1

    LOGGER.info("Location resolved: %s (%s)", config.location.name, config.location.formatted_coords())

    try:
        report = fetch_weather_data(config.location)
        LOGGER.info(
            "Weather fetched: %s, %.1f C, Rain Prob=%s",
            report.condition_description,
            report.temperature_c,
            format_optional(report.rain_probability_pct, "%"),
        )
    except RuntimeError as exc:
        LOGGER.error("Weather retrieval failed: %s", exc)
        return 1

    try:
        intl_news = fetch_top_news(
            scope="international",
            api_key=config.international_news_api_key,
            provider=config.international_news_provider,
            limit=TOP_NEWS_COUNT,
        )
        LOGGER.info("International news fetched: %d article(s) via %s", len(intl_news), config.international_news_provider)
    except (ValueError, RuntimeError) as exc:
        LOGGER.error("International news retrieval failed: %s", exc)
        return 1

    try:
        india_news = fetch_top_news(
            scope="india",
            api_key=config.indian_news_api_key,
            provider=config.indian_news_provider,
            limit=TOP_NEWS_COUNT,
        )
        LOGGER.info("Indian news fetched: %d article(s) via %s", len(india_news), config.indian_news_provider)
    except (ValueError, RuntimeError) as exc:
        LOGGER.error("Indian news retrieval failed: %s", exc)
        return 1

    try:
        send_briefing_email_smtp(config, report, intl_news, india_news)
        LOGGER.info("Briefing email sent successfully to %d recipient(s).", len(config.receiver_emails))
    except RuntimeError as exc:
        LOGGER.error("Email delivery failed: %s", exc)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(run_pipeline())
