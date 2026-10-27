"""
Risk thresholds and inventory policy parameters.

Defaults match the rules the API used before; each company can
override them through the /settings endpoint.
"""

from dataclasses import asdict, dataclass, fields


@dataclass(frozen=True)
class Thresholds:
    supplier_high_reliability: float = 0.90
    supplier_medium_reliability: float = 0.94
    supplier_high_lead_time: float = 8
    supplier_medium_lead_time: float = 6

    coverage_high_days: float = 5
    coverage_medium_days: float = 10

    stockout_buffer_days: float = 2

    service_level: float = 0.95
    review_period_days: float = 7

    # Supplier concentration: share of spend or SKUs on one supplier
    concentration_high_share: float = 0.50
    concentration_medium_share: float = 0.30

    @classmethod
    def from_settings(cls, settings) -> "Thresholds":
        """
        Build from a CompanySettings row (or None for defaults).
        """

        if settings is None:
            return cls()

        values = {}

        for field in fields(cls):
            value = getattr(settings, field.name, None)

            if value is not None:
                values[field.name] = float(value)

        return cls(**values)

    def as_dict(self) -> dict:
        return asdict(self)


DEFAULT_THRESHOLDS = Thresholds()
