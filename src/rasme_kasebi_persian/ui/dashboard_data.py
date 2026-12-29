"""Typed boundary between dashboard UI and application/database services.

The foundation release intentionally ships with an empty provider. Once the
SQLite repositories and application services are implemented, they can supply
real values through this contract. The interface never fabricates data.
"""
from dataclasses import dataclass, field
from typing import Dict, Tuple


@dataclass(frozen=True)
class DashboardMetric:
    value: str = ""
    note: str = ""
    target_page: str = ""
    target_filters: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SalesPoint:
    label: str
    value: float
    target_page: str = ""
    target_filters: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class StockSegment:
    label: str
    value: float
    display_value: str = ""
    tone: str = "accent"
    target_page: str = ""
    target_filters: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DashboardAlert:
    title: str
    occurred_at: str = ""
    severity: str = "info"
    target_page: str = ""
    target_status: str = ""
    target_filters: Dict[str, str] = field(default_factory=dict)
    category: str = "other"


@dataclass(frozen=True)
class DashboardActivityField:
    """One independently rendered value in a dashboard activity row.

    ``direction`` is presentation metadata for a field that is entirely LTR
    (for example a document reference).  Persian prose and quantities remain
    separate RTL fields; mixed-direction text is never assembled here.
    """

    label: str
    value: str
    direction: str = "rtl"
    tone: str = "normal"


@dataclass(frozen=True)
class DashboardActivity:
    """One dashboard event with a plain title and separately typed display fields."""

    time_text: str
    description: str
    tone: str = "accent"
    target_page: str = ""
    target_id: str = ""
    target_filters: Dict[str, str] = field(default_factory=dict)
    category: str = "other"
    # New structured presentation contract. ``description`` remains populated
    # for compatibility with older data sources and non-dashboard consumers.
    display_title: str = ""
    display_fields: Tuple[DashboardActivityField, ...] = ()


@dataclass(frozen=True)
class ConsignmentSummary:
    date: str
    status: str
    net_weight: str
    owner: str
    product: str
    number: str
    consignment_id: str = ""


@dataclass(frozen=True)
class DashboardSnapshot:
    metrics: Dict[str, DashboardMetric] = field(default_factory=dict)
    sales_points: Tuple[SalesPoint, ...] = ()
    stock_breakdown: Tuple[StockSegment, ...] = ()
    alerts: Tuple[DashboardAlert, ...] = ()
    activities: Tuple[DashboardActivity, ...] = ()
    consignments: Tuple[ConsignmentSummary, ...] = ()
    currency_title: str = ""


class EmptyDashboardDataSource:
    """No fake values: until repositories are connected, dashboard is empty."""

    def get_dashboard_snapshot(self):
        return DashboardSnapshot()
