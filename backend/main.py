import os
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables from .env before anything else imports them
load_dotenv(dotenv_path=Path(__file__).parent / ".env")

from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from typing import List
from pydantic import BaseModel
import json
import asyncio
import httpx

from agents.weather import fetch_marine_weather
from agents.news import scout_maritime_news
from agents.traffic import analyze_maritime_traffic
from agents.engine import run_routing_engine
from db.database import supabase
from routers.route import router as route_router
from routers.analytics import router as analytics_router
from routers.weather_agent import router as weather_agent_router
from routers.optimize import router as optimize_router
from routers.vessels import router as vessels_router
from routers.alerts import router as alerts_router
from routers.settings import router as settings_router
from routers.chat import router as chat_router
from graph.maritime_graph import find_route
import uuid

# Setup lifecycle
async def lifespan(app: FastAPI):
    print("=" * 60)
    print("  RouteMind AI Agents API - Starting Up")
    print(f"  Supabase: {'[OK] Connected' if supabase else '[--] Not configured'}")
    print(f"  Gemini:   {'[OK] Key present' if os.environ.get('GEMINI_API_KEY') else '[--] No key'}")
    print(f"  Mapbox:   {'[OK] Key present' if os.environ.get('MAPBOX_TOKEN') else '[--] No key'}")
    print(f"  Tavily:   {'[OK] Key present' if os.environ.get('TAVILY_API_KEY') else '[--] No key'}")
    print("=" * 60)
    yield
    print("RouteMind shutting down...")


app = FastAPI(
    title="RouteMind AI Agents API",
    version="2.0.0",
    description="Maritime route optimization powered by multi-agent AI and LangGraph",
    lifespan=lifespan,
)

# Allow CORS for Next.js dashboard
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register all routers
app.include_router(route_router)
app.include_router(analytics_router)
app.include_router(weather_agent_router)
app.include_router(optimize_router)
app.include_router(vessels_router)
app.include_router(alerts_router)
app.include_router(settings_router)
app.include_router(chat_router)


# ── WebSocket Connection Manager ──────────────────────────────────────────────

class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        print(f"[WS] Client connected. Total: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        print(f"[WS] Client disconnected. Total: {len(self.active_connections)}")

    async def broadcast(self, message: str):
        dead = []
        for connection in self.active_connections:
            try:
                await connection.send_text(message)
            except Exception:
                dead.append(connection)
        for d in dead:
            self.disconnect(d)

    async def broadcast_event(self, agent: str, msg: str, event_type: str = "log"):
        await self.broadcast(json.dumps({
            "type": event_type,
            "agent": agent,
            "msg": msg,
        }))


manager = ConnectionManager()


# ── Health Check ──────────────────────────────────────────────────────────────

@app.get("/")
def read_root():
    return {
        "status": "ok",
        "message": "RouteMind API v2.0 is running.",
        "endpoints": {
            "health": "/api/health",
            "fleet": "/api/route/fleet",
            "vessels": "/api/vessels",
            "alerts": "/api/alerts",
            "optimize": "/optimize-route",
            "optimize_stream": "/optimize-route/stream",
            "analytics": "/api/analytics/summary",
            "settings": "/api/settings",
            "chat": "/api/chat",
        },
    }


@app.get("/api/health")
async def health_check():
    """
    Connectivity health check for all external services.
    Returns status for each service so the dashboard can show live indicators.
    """
    results = {}

    # Supabase
    if supabase:
        try:
            supabase.table("vessels").select("id").limit(1).execute()
            results["supabase"] = {"status": "ok", "message": "Connected"}
        except Exception as e:
            results["supabase"] = {"status": "error", "message": str(e)}
    else:
        results["supabase"] = {"status": "not_configured", "message": "SUPABASE_URL/KEY not set"}

    # Gemini
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        try:
            from google import genai
            client = genai.Client(api_key=gemini_key)
            # Quick test with minimal prompt
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents="Reply with just: ok",
            )
            results["gemini"] = {"status": "ok", "message": f"Connected ({response.text.strip()[:20]})"}
        except Exception as e:
            results["gemini"] = {"status": "error", "message": str(e)[:100]}
    else:
        results["gemini"] = {"status": "not_configured", "message": "GEMINI_API_KEY not set"}

    # Mapbox
    mapbox_token = os.environ.get("MAPBOX_TOKEN")
    if mapbox_token:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"https://api.mapbox.com/tokens/v2?access_token={mapbox_token}"
                )
                if resp.status_code == 200:
                    results["mapbox"] = {"status": "ok", "message": "Token valid"}
                else:
                    results["mapbox"] = {"status": "error", "message": f"HTTP {resp.status_code}"}
        except Exception as e:
            results["mapbox"] = {"status": "error", "message": str(e)[:100]}
    else:
        results["mapbox"] = {"status": "not_configured", "message": "MAPBOX_TOKEN not set"}

    # Open-Meteo (no key required)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                "https://marine-api.open-meteo.com/v1/marine?latitude=0&longitude=0&hourly=wave_height&forecast_days=1"
            )
            results["open_meteo"] = {
                "status": "ok" if resp.status_code == 200 else "error",
                "message": f"HTTP {resp.status_code}",
            }
    except Exception as e:
        results["open_meteo"] = {"status": "error", "message": str(e)[:100]}

    # Tavily
    tavily_key = os.environ.get("TAVILY_API_KEY")
    results["tavily"] = {
        "status": "configured" if tavily_key else "not_configured",
        "message": "Key present" if tavily_key else "TAVILY_API_KEY not set (using geo-heuristic fallback)",
    }

    overall = "ok" if all(v["status"] in ("ok", "configured", "not_configured") for v in results.values()) else "degraded"
    return {"overall": overall, "services": results}


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws/agent-logs")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            # Echo pings back
            if data == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        manager.disconnect(websocket)


# ── Legacy Agent Trigger ──────────────────────────────────────────────────────

class TriggerRequest(BaseModel):
    route_id: str
    lat: float
    lng: float
    origin: str
    destination: str


@app.post("/api/agents/trigger")
async def trigger_agents(req: TriggerRequest):
    """
    Legacy endpoint: triggers the full MAS cycle for a given route.
    Broadcasts progress over WebSocket and saves result to Supabase.
    """
    await manager.broadcast_event("System", f"Triggering MAS cycle for Route: {req.route_id}…", "system_start")

    await manager.broadcast_event("Weather", f"Polling Open-Meteo at coords {req.lat},{req.lng}…")
    await manager.broadcast_event("News", f"Searching OSINT databases for region {req.origin}…")
    await manager.broadcast_event("Traffic", "Running geospatial chokepoint AIS scan…")

    weather_report, news_report, traffic_report = await asyncio.gather(
        fetch_marine_weather(req.lat, req.lng),
        scout_maritime_news(req.origin, req.lat, req.lng),
        analyze_maritime_traffic(req.origin, req.lat, req.lng),
    )

    await manager.broadcast_event("System", "Sensory agents completed. Dispatching to Gemini RL logic core…")
    await manager.broadcast_event("Routing", f"Computing NetworkX Dijkstra path: {req.origin} → {req.destination}…")

    extra_risk_dict = {}
    wx_risk = weather_report.get("risk_factor", 0.0)
    wx_wind = weather_report.get("wind_speed", 0)
    wx_wave = weather_report.get("wave_height", 0)
    wx_precip = weather_report.get("precipitation", 0)

    lane_key = f"{req.origin}->{req.destination}"
    if wx_risk > 0.4 or wx_wind > 20 or wx_wave > 4.0:
        extra_risk_dict[lane_key] = extra_risk_dict.get(lane_key, 1.0) * (1.0 + wx_risk)
    elif wx_wind > 10 or wx_wave > 2.0 or wx_precip > 5:
        extra_risk_dict[lane_key] = extra_risk_dict.get(lane_key, 1.0) * 1.2

    sentiment_score = news_report.get("local_sentiment_score", 0)
    if news_report.get("disruption_detected") and sentiment_score < -0.4:
        extra_risk_dict[lane_key] = extra_risk_dict.get(lane_key, 1.0) * 2.0

    if traffic_report and traffic_report.get("congestionScore", 0) > 75:
        extra_risk_dict[lane_key] = extra_risk_dict.get(lane_key, 1.0) * 1.3

    graph_route = find_route(req.origin, req.destination, extra_risk=extra_risk_dict)

    decision_json = await run_routing_engine(
        weather_data=weather_report,
        news_data=news_report,
        traffic_data=traffic_report,
        graph_route=graph_route,
        route_details={
            "id": req.route_id,
            "lat": req.lat,
            "lng": req.lng,
            "origin": req.origin,
            "destination": req.destination,
        },
    )

    risk_score = decision_json.get("riskScore", "N/A")
    recommendation = decision_json.get("recommendation", "N/A")
    await manager.broadcast_event(
        "Routing",
        f"Decision Rendered. Risk Score: {risk_score}. Recommendation: {recommendation}",
        "decision",
    )

    if supabase is not None:
        try:
            log_entry = {
                "route_id": req.route_id,
                "risk_score": float(decision_json.get("riskScore", 0)),
                "confidence": float(decision_json.get("confidence", 0)),
                "recommendation": decision_json.get("recommendation", "Unknown"),
                "reasoning": decision_json.get("reasoning", "Vessel intelligence analyzed."),
                "raw_data": {
                    "weather": weather_report,
                    "news": news_report,
                    "traffic": traffic_report,
                },
                "alternative_route": decision_json.get("alternativeRoute", None),
            }
            supabase.table("prediction_logs").insert(log_entry).execute()
        except Exception as e:
            print("Failed to save to Supabase:", e)

    return {"status": "success", "prediction": decision_json}
