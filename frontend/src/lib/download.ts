// Pure helpers behind the customer-quotation download menu. No React and no fetch here, so the
// path and filename rules can be tested directly with `node --test` (frontend/tests).
//
// The server renders both formats from the same canonical payload:
//   GET /api/v1/customer-quotes/{id}/document?format=pdf
//   GET /api/v1/customer-quotes/{id}/document?format=docx
// PDFs are served inline (preview), Word files as an attachment; we always download a named file.

export type QuoteDocumentFormat = "pdf" | "docx";

export const QUOTE_DOCUMENT_FORMATS: readonly QuoteDocumentFormat[] = ["pdf", "docx"];

/** The document endpoint for one quotation. `format` selects the renderer. */
export function quoteDocumentPath(quoteId: string, format: QuoteDocumentFormat): string {
  return `/api/v1/customer-quotes/${encodeURIComponent(quoteId)}/document?format=${format}`;
}

/**
 * `attachment; filename="CQ-2026-0001.docx"` -> `CQ-2026-0001.docx`.
 * Also accepts unquoted names and the RFC 5987 `filename*=UTF-8''...` form. Returns null when the
 * header is missing or carries no filename.
 */
export function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const match = /filename\*?=(?:UTF-8'')?("?)([^";]+)\1/i.exec(header);
  const raw = match?.[2]?.trim();
  if (!raw) return null;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/** Replaces anything that could escape a folder or break an OS filename; never trusts the server. */
export function safeFilename(name: string, fallback: string): string {
  const cleaned = name
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/[\\/:*?"<>|]/g, "-")
    .replace(/^\.+/, "")
    .trim();
  return cleaned || fallback;
}

/**
 * The name to save under: the server's header when the API exposes it, otherwise the same name the
 * server would have produced (`<quotation reference>.<format>`) and finally a stable fallback.
 */
export function documentFilename(
  header: string | null,
  reference: string | null | undefined,
  quoteId: string,
  format: QuoteDocumentFormat,
): string {
  const fallback = `customer-quote-${quoteId}.${format}`;
  const fromHeader = filenameFromDisposition(header);
  if (fromHeader) return safeFilename(fromHeader, fallback);
  const base = (reference ?? "").trim();
  return safeFilename(base ? `${base}.${format}` : fallback, fallback);
}
