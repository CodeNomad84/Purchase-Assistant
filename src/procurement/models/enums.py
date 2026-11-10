from enum import StrEnum


class OrganizationStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


class MembershipStatus(StrEnum):
    """Organization membership is separate from role assignments: deactivating a membership
    suspends the user in ONE organization without touching their roles or global identity."""

    ACTIVE = "active"
    DEACTIVATED = "deactivated"


class ComparisonStatus(StrEnum):
    """A comparison is DRAFT until a recommendation is recorded. Neither state is an approval."""

    DRAFT = "draft"
    RECOMMENDED = "recommended"


class ApprovalRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"
    SUPERSEDED = "superseded"


class ApprovalStepStatus(StrEnum):
    WAITING = "waiting"  # an earlier stage has not completed
    ACTIVE = "active"
    APPROVED = "approved"
    CLOSED = "closed"  # the request ended (rejected / changes requested / superseded) first


class StepDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class SupplierStatus(StrEnum):
    """Discovery or import never produces APPROVED; that requires an explicit approval workflow."""

    CANDIDATE = "candidate"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    BLOCKED = "blocked"


class InquiryStatus(StrEnum):
    """Request lifecycle (transition rules: services/rfq/lifecycle.py).

    OPEN means "submitted and collecting quotations". IMPORTED is the legacy-import equivalent of
    OPEN. EVALUATION, APPROVAL_PENDING, APPROVED and REJECTED follow the comparison and approval
    records and are set only by those workflows, never directly by a client."""

    DRAFT = "draft"
    IMPORTED = "imported"
    OPEN = "open"
    EVALUATION = "evaluation"
    APPROVAL_PENDING = "approval_pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class DocumentStatus(StrEnum):
    REGISTERED = "registered"
    PARSED = "parsed"
    PARSED_WITH_ERRORS = "parsed_with_errors"
    OCR_REQUIRED = "ocr_required"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"


class ExtractionRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class ValidationOutcome(StrEnum):
    NOT_VALIDATED = "not_validated"
    PASSED = "passed"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"


class SourcingRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CandidateStatus(StrEnum):
    DISCOVERED = "discovered"
    SHORTLISTED = "shortlisted"
    REJECTED = "rejected"


class QuoteStatus(StrEnum):
    RECEIVED = "received"
    UNDER_REVIEW = "under_review"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class PurchaseOrderStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SENT = "sent"
    CANCELLED = "cancelled"
    CLOSED = "closed"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DELIVERED = "delivered"
    FAILED = "failed"
    DEAD = "dead"


class LedgerStatus(StrEnum):
    IMPORTED = "imported"
    QUARANTINED = "quarantined"


class ReviewStatus(StrEnum):
    PENDING = "pending"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class InquiryReviewStatus(StrEnum):
    """Category-manager review workflow of an inquiry's supplier comparison."""

    NOT_READY = "not_ready"
    PENDING_REVIEW = "pending_review"
    CLARIFICATION_REQUESTED = "clarification_requested"
    APPROVED = "approved"
    REJECTED = "rejected"


class ReviewDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    CLARIFICATION_REQUESTED = "clarification_requested"


class ImportJobStatus(StrEnum):
    PREVIEW = "preview"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class SearchKind(StrEnum):
    """Discovery and availability are cached separately: they age at different speeds."""

    DISCOVERY = "discovery"
    AVAILABILITY = "availability"


class SearchStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


class AvailabilityStatus(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"
    STALE = "stale"


class SalesRequestOrigin(StrEnum):
    """Where a customer request came from. All three converge on one canonical record."""

    EMAIL = "email"
    MANUAL = "manual"
    INTERNAL = "internal"


class SalesRequestStatus(StrEnum):
    """Customer-request lifecycle (transition rules: services/sales/lifecycle.py)."""

    DRAFT = "draft"
    OPEN = "open"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class CustomerQuoteStatus(StrEnum):
    """A quotation we send a customer. Content lives in immutable revisions."""

    DRAFT = "draft"
    READY = "ready"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"
