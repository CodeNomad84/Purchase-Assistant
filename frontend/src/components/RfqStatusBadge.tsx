"use client";

import { type RfqStatus } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { Badge } from "@/components/ui";

const TONE: Record<RfqStatus, "green" | "amber" | "red" | "slate" | "blue"> = {
  draft: "slate",
  imported: "slate",
  open: "blue",
  evaluation: "blue",
  approval_pending: "amber",
  approved: "green",
  rejected: "red",
  closed: "slate",
  cancelled: "slate",
};

export function RfqStatusBadge({ status }: { status: RfqStatus }) {
  const { t } = useI18n();
  return (
    <span data-testid="rfq-status" data-status={status}>
      <Badge tone={TONE[status]}>{t.rfqs.status[status] ?? status}</Badge>
    </span>
  );
}
