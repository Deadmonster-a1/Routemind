import os
import httpx
import logging

logger = logging.getLogger(__name__)

# Try to load VADER; fall back gracefully if not installed
try:
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
    analyzer = SentimentIntensityAnalyzer()
    _VADER_AVAILABLE = True
except ImportError:
    logger.warning("vaderSentiment not installed — using keyword-based sentiment fallback")
    analyzer = None
    _VADER_AVAILABLE = False

import math

# Known maritime conflict/risk zones [lon, lat, radius_km, risk_score, label]
_CONFLICT_ZONES = [
    (43.5,  12.5, 600, 0.85, "Red Sea / Houthi Activity"),
    (50.0,  12.0, 400, 0.80, "Gulf of Aden Piracy"),
    (48.0,   7.0, 350, 0.75, "Somali Coast Piracy"),
    (3.5,    6.5, 300, 0.55, "Gulf of Guinea Piracy"),
    (114.0, 16.0, 500, 0.45, "South China Sea Disputes"),
    (56.5,  26.5, 250, 0.70, "Strait of Hormuz Tension"),
    (30.0,  32.5, 150, 0.50, "Suez Canal Zone Unrest"),
    (-5.0,  36.0, 200, 0.30, "Strait of Gibraltar Traffic"),
]


def _haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _geo_risk_for_coords(lat: float, lon: float) -> tuple[float, str]:
    """
    Deterministic geographic risk assessment based on known conflict zones.
    Returns (risk_score 0-1, zone_label).
    """
    max_risk = 0.05
    zone_label = "No active conflict zones detected"
    for z_lon, z_lat, radius, risk, label in _CONFLICT_ZONES:
        d = _haversine_km(lon, lat, z_lon, z_lat)
        if d < radius:
            zone_risk = risk * (1 - d / radius)
            if zone_risk > max_risk:
                max_risk = zone_risk
                zone_label = label
    return round(min(max_risk, 1.0), 3), zone_label


def _sentiment_score(text: str) -> float:
    """Return compound sentiment score. Falls back to keyword counting."""
    if _VADER_AVAILABLE and analyzer:
        return analyzer.polarity_scores(text)['compound']
    negative_words = ['piracy', 'conflict', 'unrest', 'blocked', 'incident', 'disruption',
                      'attack', 'severe', 'delay', 'storm', 'protest', 'crisis', 'tension']
    positive_words = ['clear', 'normal', 'safe', 'improving', 'resolved', 'open', 'stable']
    text_lower = text.lower()
    neg = sum(text_lower.count(w) for w in negative_words)
    pos = sum(text_lower.count(w) for w in positive_words)
    total = neg + pos
    if total == 0:
        return 0.0
    return (pos - neg) / total


async def scout_maritime_news(region: str, lat: float = 0.0, lon: float = 0.0):
    """
    Multi-source news and geopolitical risk assessment.

    Priority:
    1. Tavily API (if key present) — live OSINT news scraping
    2. Deterministic geographic heuristic — based on known conflict zones
    """
    tavily_key = os.environ.get("TAVILY_API_KEY")

    if tavily_key:
        query = f"maritime shipping logistics incidents disruptions {region} today"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": tavily_key,
                        "query": query,
                        "search_depth": "basic",
                        "max_results": 4,
                    },
                )
                if res.status_code == 200:
                    results = res.json().get('results', [])
                    if results:
                        scored = []
                        for r in results:
                            content = r.get('content', '') or r.get('title', '')
                            score = _sentiment_score(content)
                            scored.append({
                                "title": r.get('title', ''),
                                "content": content[:300],
                                "sentiment_score": score,
                            })

                        negative_news = [r for r in scored if r["sentiment_score"] < -0.2]

                        if negative_news:
                            summary = " | ".join(r["content"][:120] for r in negative_news[:2])
                            avg_sentiment = sum(r["sentiment_score"] for r in negative_news) / len(negative_news)
                            headlines = [f"{r['title']} (Sent: {round(r['sentiment_score'], 2)})" for r in negative_news]
                            return {
                                "status": "live",
                                "summary": summary,
                                "headlines": headlines,
                                "local_sentiment_score": round(avg_sentiment, 3),
                                "disruption_detected": True,
                                "source": "tavily",
                            }
                        else:
                            avg_sentiment = sum(r["sentiment_score"] for r in scored) / len(scored)
                            return {
                                "status": "live",
                                "summary": "No significant negative maritime disruptions detected for this region.",
                                "headlines": [r['title'] for r in scored],
                                "local_sentiment_score": round(avg_sentiment, 3),
                                "disruption_detected": False,
                                "source": "tavily",
                            }
        except Exception as e:
            logger.error(f"Tavily error: {e}")

    # ── Deterministic geographic fallback ─────────────────────────────────────
    geo_risk, zone_label = _geo_risk_for_coords(lat, lon)
    disruption = geo_risk > 0.3

    if disruption:
        summary = f"Geographic risk zone detected: {zone_label}. Risk level: {geo_risk:.0%}."
        sentiment = -geo_risk  # Negative sentiment for risk zones
    else:
        summary = "No active maritime risk zones detected for this position."
        sentiment = 0.1

    return {
        "status": "geo_heuristic",
        "summary": summary,
        "headlines": [f"Geographic Intel: {zone_label}"],
        "local_sentiment_score": round(sentiment, 3),
        "disruption_detected": disruption,
        "source": "geographic_heuristic",
        "risk_score": geo_risk,
    }
