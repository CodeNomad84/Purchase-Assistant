"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from procurement.models.auth import AuthLoginAttempt, AuthSession, PasswordResetToken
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
    OrganizationMembership,
    Permission,
    PlatformAdmin,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.legacy import LegacyImportRecord, SupplierReviewCandidate
from procurement.models.platform import AuditLog, OutboxEvent, PlatformAuditEvent
from procurement.models.product import HistoricalQuote, Product, ProductAlias, SupplierProduct
from procurement.models.review import ImportJob, InquiryApproval
from procurement.models.sales import Customer, CustomerQuote, CustomerQuoteRevision, SalesRequest
from procurement.models.search import AvailabilityCheck, SearchCache, SearchCacheResult
from procurement.models.workflow import (
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalStep,
    ApprovalStepDecision,
    Comparison,
    ComparisonEntry,
)

__all__ = [
    "Approval",
    "ApprovalPolicy",
    "ApprovalRequest",
    "ApprovalStep",
    "ApprovalStepDecision",
    "AuditLog",
    "AuthLoginAttempt",
    "AuthSession",
    "AvailabilityCheck",
    "Comparison",
    "ComparisonEntry",
    "Customer",
    "CustomerQuote",
    "CustomerQuoteRevision",
    "ExtractionRun",
    "HistoricalQuote",
    "ImportJob",
    "Inquiry",
    "InquiryApproval",
    "LegacyImportRecord",
    "LineItem",
    "Organization",
    "OrganizationMembership",
    "OutboxEvent",
    "PasswordResetToken",
    "Permission",
    "PlatformAdmin",
    "PlatformAuditEvent",
    "Product",
    "ProductAlias",
    "PurchaseOrder",
    "PurchaseOrderRevision",
    "Quote",
    "QuoteRevision",
    "Role",
    "RolePermission",
    "SalesRequest",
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
