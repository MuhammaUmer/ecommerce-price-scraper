from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class StoreConfig:
    store_id: str
    store_url: str
    store_domain: str
    store_name: str
    store_role: str  # "client" | "competitor"
    product_limit: int = 500
    job_name: str = ""
    currency: str = "USD"  # P0 v3: pinned reporting currency for this store
    resume: bool = True
    use_browser: bool = False
    strict_shopify_check: bool = True


@dataclass
class StoreJobResult:
    store_id: str
    store_url: str
    store_domain: str
    store_name: str
    store_role: str
    requested_limit: int
    extracted_count: int = 0
    status: str = "pending"  # pending | running | completed | partial | rate_limited | restricted | non_shopify | failed
    platform_detected: str = "unknown"
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    duration_seconds: float = 0.0
    error_count: int = 0
    rate_limited: bool = False
    access_restricted: bool = False
    retry_after: Optional[float] = None
    output_location: Optional[str] = None
    resume_job_name: str = ""
    currency: Optional[str] = None  # P0 v3: dominant currency observed in extracted products
    currency_mismatch: bool = False  # P0 v3: True when observed currency != pinned currency
    currencies_observed: List[str] = field(default_factory=list)  # P0 v3
    error_message: Optional[str] = None
    stats: Dict[str, Any] = field(default_factory=dict)
    records: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class DataQualityReport:
    store_id: str
    store_domain: str
    store_name: str
    store_role: str
    requested_limit: int = 0
    products_extracted: int = 0
    missing_requested_records: int = 0
    extraction_completion_pct: float = 0.0
    unique_products: int = 0
    duplicates_removed: int = 0
    missing_titles: int = 0
    missing_urls: int = 0
    missing_prices: int = 0
    missing_vendors: int = 0
    missing_images: int = 0
    missing_skus: int = 0
    missing_currencies: int = 0
    with_variants: int = 0
    validated_records: int = 0
    warning_records: int = 0
    valid_usable_records: int = 0
    incomplete_records: int = 0
    invalid_records: int = 0
    unverified_records: int = 0
    percentages: Dict[str, float] = field(default_factory=dict)
    duplicate_events: List[Dict[str, Any]] = field(default_factory=list)
    issues: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class MatchResult:
    match_id: str
    client_store_id: str
    client_store_domain: str
    competitor_store_id: str
    competitor_store_domain: str
    client_product: Dict[str, Any]
    competitor_product: Optional[Dict[str, Any]]
    classification: str  # Exact Match | Probable Match | Possible Match | Unmatched
    method: str
    confidence: float
    evidence: str
    needs_human_review: bool = False


@dataclass
class IntelligenceResult:
    generated_at: str
    client_store: StoreJobResult
    competitor_stores: List[StoreJobResult]
    standardized_client_products: List[Dict[str, Any]]
    standardized_competitor_products: List[Dict[str, Any]]
    quality_reports: Dict[str, DataQualityReport]
    matches: List[Dict[str, Any]]
    price_comparisons: List[Dict[str, Any]]
    potential_catalog_gaps: List[Dict[str, Any]]
    client_only_products: List[Dict[str, Any]]
    unmatched_client_products: List[Dict[str, Any]]
    unmatched_competitor_products: List[Dict[str, Any]]
    category_differences: List[Dict[str, Any]]
    store_comparisons: List[Dict[str, Any]]
    competitor_summaries: List[Dict[str, Any]]
    price_summary: Dict[str, Any]
    catalog_summary: Dict[str, Any]
    executive_findings: List[str]
    review_warnings: List[str]
    potential_opportunities: List[Dict[str, Any]] = field(default_factory=list)
    # PriceEye features (2026-11-26): proxy-ranked Products To Add + dashboard.
    products_to_add: List[Dict[str, Any]] = field(default_factory=list)
    monitoring_dashboard: Dict[str, Any] = field(default_factory=dict)
