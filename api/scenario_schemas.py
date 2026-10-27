"""Request contracts of the saved-scenario endpoints (3.10). Parameters are validated per kind in core/scenarios.py."""

from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class ScenarioCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    scope: str = Field(..., description="PRODUCT, LOCATION, SUPPLIER or NETWORK.")
    kind: str = Field(default="SIMULATION", description="SIMULATION (demand / supply what-if) or DISRUPTION (a supplier or location closed).")
    product_id: Optional[int] = Field(default=None, ge=1)
    location_id: Optional[int] = Field(default=None, ge=1)
    supplier_id: Optional[int] = Field(default=None, ge=1)
    parameters: dict = Field(default_factory=dict, description="Per kind; see the README (Saved scenarios).")
    visibility: str = Field(default="PRIVATE", description="PRIVATE (you and administrators) or COMPANY (everyone, read-only).")
    run: bool = Field(default=True, description="Run now (small scope) or queue for the worker (large scope); false saves a draft.")


class ScenarioUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    visibility: Optional[str] = None
