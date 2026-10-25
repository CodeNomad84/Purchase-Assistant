"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from procurement.models.auth import AuthLoginAttempt, AuthSession
from procurement.models.catalog import (
    ExtractionRun,
    Inquiry,
    LineItem,
    SourceDocument,
    SourcingCandidate,
    SourcingRun,
    Supplier,
)
from procurement.models.commercial import (
    Approval,
    PurchaseOrder,
    PurchaseOrderRevision,
    Quote,
    QuoteRevision,
)
from procurement.models.identity import (
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.legacy import LegacyImportRecord, SupplierReviewCandidate
from procurement.models.platform import AuditLog, OutboxEvent
from procurement.models.product import HistoricalQuote, Product, ProductAlias, SupplierProduct
from procurement.models.review import ImportJob, InquiryApproval
from procurement.models.search import AvailabilityCheck, SearchCache, SearchCacheResult

__all__ = [
    "Approval",
    "AuditLog",
    "AuthLoginAttempt",
    "AuthSession",
    "AvailabilityCheck",
    "ExtractionRun",
    "HistoricalQuote",
    "ImportJob",
    "Inquiry",
    "InquiryApproval",
    "LegacyImportRecord",
    "LineItem",
    "Organization",
    "OutboxEvent",
    "Permission",
    "Product",
    "ProductAlias",
    "PurchaseOrder",
    "PurchaseOrderRevision",
    "Quote",
    "QuoteRevision",
    "Role",
    "RolePermission",
    "SearchCache",
    "SearchCacheResult",
    "SourceDocument",
    "SourcingCandidate",
    "SourcingRun",
    "Supplier",
    "SupplierProduct",
    "SupplierReviewCandidate",
    "User",
    "UserRoleAssignment",
]
