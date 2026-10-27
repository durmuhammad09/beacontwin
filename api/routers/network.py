"""
Supply network map (3.4): GET /network (nodes and lanes with risk), node details, geocoding of addresses
(ADMIN) and disruption mode (what if this supplier / location is closed for N days). See core/network.py.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from api.schemas import DisruptionRequest, GeocodeRequest
from core import external_signals, geocoding, network
from core.errors import ConflictError, NotFoundError
from database.models import Location, Supplier, User
from database.session import get_db
from security.dependencies import get_current_user, require_admin
from security.middleware import limiter


router = APIRouter(prefix="/network", tags=["network"])

NodeType = Literal["supplier", "location"]


@router.get("")
@limiter.limit("30/minute")
def get_network(
    request: Request,
    days: int = Query(network.DEFAULT_WINDOW_DAYS, ge=7, le=365, description="Window for lane volumes and transfers."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Nodes (suppliers, locations) with coordinates and risk, and edges (lanes, potential lanes, transfers)."""

    return network.build_network(db, current_user.company_id, days=days)


@router.get("/events")
@limiter.limit("30/minute")
def get_network_events(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """3.5: active outside events (weather, disasters, news) matched to this company, as map overlay points with radius."""

    return external_signals.overlay(db, current_user.company_id)


@router.get("/nodes/{node_type}/{node_id}")
@limiter.limit("60/minute")
def get_node(
    request: Request,
    node_type: NodeType,
    node_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Products and open purchase orders of one node (404 for another company's id)."""

    return network.node_details(db, current_user.company_id, node_type, node_id)


@router.post("/geocode")
@limiter.limit("6/minute")
def geocode(
    request: Request,
    payload: GeocodeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Look up coordinates for suppliers / locations that have an address but no coordinates, with the
    configured GEOCODER (at most `limit` provider calls per request; cached lookups are free).
    """

    company_id = current_user.company_id
    geocoder = geocoding.get_geocoder()

    if geocoder.name == "none":
        raise ConflictError(
            "Geocoding is not enabled on this server (GEOCODER=none). Enter latitude and longitude by hand."
        )

    ids = {}

    for kind, model, wanted in (
        ("supplier", Supplier, payload.supplier_ids), ("location", Location, payload.location_ids),
    ):
        if wanted:
            found = db.query(model.id).filter(model.company_id == company_id, model.id.in_(set(wanted))).count()

            if found != len(set(wanted)):
                raise NotFoundError(f"{kind.title()} not found.")

            ids[kind] = list(set(wanted))

    result = geocoding.geocode_missing(
        db, company_id, kinds=tuple(payload.kinds), ids=ids, limit=payload.limit, geocoder=geocoder
    )
    db.commit()
    return result


@router.post("/disruption")
@limiter.limit("10/minute")
def disruption(
    request: Request,
    payload: DisruptionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Close a supplier or location for N days and simulate every affected product. Read-only computation
    (a VIEWER may run it, like /simulate-scenario); nothing is written.
    """

    return network.run_disruption(
        db, current_user.company_id, payload.node_type, payload.node_id, payload.days,
        max_products=payload.max_products, runs=payload.monte_carlo_runs,
    )
