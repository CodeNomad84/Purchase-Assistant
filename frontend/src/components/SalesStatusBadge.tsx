"use client";

import { type CustomerQuoteStatus, type SalesRequestStatus } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { Badge } from "@/components/ui";

const REQUEST_TONE: Record<SalesRequestStatus, "green" | "amber" | "red" | "slate" | "blue"> = {
  draft: "slate",
  open: "blue",
  sent: "amber",
  accepted: "green",
  rejected: "red",
  closed: "slate",
  cancelled: "slate",
};

const QUOTE_TONE: Record<CustomerQuoteStatus, "green" | "amber" | "red" | "slate" | "blue"> = {
  draft: "slate",
  ready: "blue",
  sent: "amber",
  accepted: "green",
  rejected: "red",
  expired: "red",
  superseded: "slate",
};

export function SalesRequestStatusBadge({ status }: { status: SalesRequestStatus }) {
  const { t } = useI18n();
  return (
    <span data-testid="sales-request-status" data-status={status}>
      <Badge tone={REQUEST_TONE[status] ?? "slate"}>{t.salesRequests.status[status] ?? status}</Badge>
    </span>
  );
}

export function CustomerQuoteStatusBadge({ status }: { status: CustomerQuoteStatus }) {
  const { t } = useI18n();
  return (
    <span data-testid="customer-quote-status" data-status={status}>
      <Badge tone={QUOTE_TONE[status] ?? "slate"}>{t.customerQuotes.status[status] ?? status}</Badge>
    </span>
  );
}
