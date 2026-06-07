"""
Pydantic models for RouteMind database entities.
Used for request/response validation and Supabase data shaping.
"""

from pydantic import BaseModel, Field
from typing import Optional, List, Any
from datetime import datetime


# ── Shared sub-models ─────────────────────────────────────────────────────────

class PortLocation(BaseModel):
    name: str
    lat: float
    lng: float

class Waypoint(BaseModel):
    lat: float
    lng: float


# ── Vessel ────────────────────────────────────────────────────────────────────

class Vessel(BaseModel):
    id: str
    vessel: str
    status: str = "normal"          # normal | warning | critical
    eta: Optional[str] = None
    cargo: Optional[str] = None
    origin: PortLocation
    destination: PortLocation
    waypoints: List[Waypoint] = []
    distance_total: float = 0
    distance_covered: float = 0
    risk_score: int = 0
    name: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

class VesselUpdate(BaseModel):
    """Partial update model for PATCH requests."""
    status: Optional[str] = None
    risk_score: Optional[int] = None
    distance_covered: Optional[float] = None
    eta: Optional[str] = None


# ── Alert ─────────────────────────────────────────────────────────────────────

class Alert(BaseModel):
    id: Optional[str] = None
    type: str                       # weather | conflict | traffic | piracy | system
    severity: str                   # low | medium | high | critical
    region: Optional[str] = None
    title: str
    description: Optional[str] = None
    affected_routes: List[str] = []
    acknowledged: bool = False
    created_at: Optional[datetime] = None

class AlertCreate(BaseModel):
    type: str
    severity: str
    region: Optional[str] = None
    title: str
    description: Optional[str] = None
    affected_routes: List[str] = []


# ── System Config ─────────────────────────────────────────────────────────────

class RiskWeights(BaseModel):
    weather: float = Field(default=0.28, ge=0.0, le=1.0)
    traffic: float = Field(default=0.22, ge=0.0, le=1.0)
    news: float    = Field(default=0.15, ge=0.0, le=1.0)
    distance: float = Field(default=0.20, ge=0.0, le=1.0)
    duration: float = Field(default=0.15, ge=0.0, le=1.0)

class Thresholds(BaseModel):
    reroute_risk: int = Field(default=70, ge=0, le=100)
    min_confidence: int = Field(default=85, ge=0, le=100)

class AlertRules(BaseModel):
    weather: bool = True
    conflict: bool = True
    traffic: bool = True
    piracy: bool = True

class SystemConfig(BaseModel):
    risk_weights: RiskWeights = RiskWeights()
    thresholds: Thresholds = Thresholds()
    alert_rules: AlertRules = AlertRules()


# ── Prediction Log ────────────────────────────────────────────────────────────

class PredictionLog(BaseModel):
    id: Optional[str] = None
    route_id: Optional[str] = None
    risk_score: float = 0
    confidence: float = 0
    recommendation: Optional[str] = None
    reasoning: Optional[str] = None
    raw_data: Optional[Any] = None
    alternative_route: Optional[Any] = None
    created_at: Optional[datetime] = None
