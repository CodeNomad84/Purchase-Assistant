"use client";

import { useState } from "react";
import { apiDownload } from "@/lib/api";
import {
  documentFilename,
  quoteDocumentPath,
  type QuoteDocumentFormat,
} from "@/lib/download";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { errorText } from "@/components/ui";

/**
 * Downloads a customer quotation in one of the formats the API renders from the same payload.
 * The bytes are fetched with the session/development credentials (an <a href> could not carry
 * them), then saved under the server's filename when it is visible, or a derived one otherwise.
 */
export function ExportMenu({
  quoteId,
  reference,
  email,
  onError,
}: {
  quoteId: string;
  reference: string | null;
  email: string | undefined;
  onError?: (message: string | null) => void;
}) {
  const { t } = useI18n();
  const m = t.customerQuotes;
  const mRef = useMessagesRef();
  const [busy, setBusy] = useState<QuoteDocumentFormat | null>(null);

  async function run(format: QuoteDocumentFormat, details: HTMLDetailsElement | null) {
    details?.removeAttribute("open");
    if (!email || busy) return;
    setBusy(format);
    onError?.(null);
    try {
      const file = await apiDownload(quoteDocumentPath(quoteId, format), email);
      const filename = documentFilename(file.filename, reference, quoteId, format);
      const url = URL.createObjectURL(file.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      onError?.(errorText(error, mRef.current));
    } finally {
      setBusy(null);
    }
  }

  return (
    <details className="relative inline-block" data-testid="quote-export">
      <summary className="cursor-pointer list-none rounded bg-blue-700 px-4 py-2 text-sm font-medium text-white hover:bg-blue-800 [&::-webkit-details-marker]:hidden">
        {busy ? m.downloading : m.exportTitle}{" "}
        <span aria-hidden="true" className="text-xs">
          ▾
        </span>
      </summary>
      <div className="absolute z-10 mt-1 flex min-w-[13rem] flex-col rounded border border-slate-200 bg-white py-1 text-sm shadow-lg">
        <button
          type="button"
          data-testid="quote-export-pdf"
          disabled={busy !== null || !email}
          onClick={(e) =>
            void run("pdf", e.currentTarget.closest<HTMLDetailsElement>("details"))
          }
          className="px-3 py-1.5 text-start hover:bg-slate-50 disabled:opacity-50"
        >
          {m.exportPdf}
        </button>
        <button
          type="button"
          data-testid="quote-export-docx"
          disabled={busy !== null || !email}
          onClick={(e) =>
            void run("docx", e.currentTarget.closest<HTMLDetailsElement>("details"))
          }
          className="px-3 py-1.5 text-start hover:bg-slate-50 disabled:opacity-50"
        >
          {m.exportWord}
        </button>
        <p className="border-t border-slate-100 px-3 pt-1.5 pb-1 text-xs text-slate-500">
          {m.exportHint}
        </p>
      </div>
    </details>
  );
}
