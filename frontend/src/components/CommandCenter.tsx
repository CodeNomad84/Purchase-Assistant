"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ALERTS_DEFAULT_WITHIN_DAYS,
  ALERTS_MAX_WITHIN_DAYS,
  alertsGet,
  assistantChat,
  assistantChatFile,
  type AlertItem,
  type AlertsBoard,
  type ChatReply,
} from "@/lib/api";
import { formatAmount, formatDate, localizeDigits } from "@/lib/format";
import { useI18n, useMessagesRef } from "@/lib/i18n";
import { useUser } from "@/lib/user";
import { Alert, Badge, errorText } from "@/components/ui";

const inputClass = "mt-1 w-full rounded border border-slate-300 bg-white px-2 py-1.5";

const SEVERITY_TONE = { critical: "red", warning: "amber", info: "blue" } as const;
const SEVERITY_BORDER = {
  critical: "border-red-300 bg-red-50",
  warning: "border-amber-300 bg-amber-50",
  info: "border-blue-200 bg-blue-50",
} as const;

/** One asked question and the answer that came back (or the error that stopped it). */
interface Turn {
  id: number;
  question: string;
  filename: string | null;
  reply: ChatReply | null;
  failed: string | null;
}

/**
 * The AI command center: the landing page. It asks the server-authored questions one at a time and
 * shows the alert board the answers are drawn from, so a card and an answer can never disagree.
 * Shared by `/` (the default landing page) and `/assistant` (kept as a stable alias).
 */
export function CommandCenter() {
  const { current } = useUser();
  const email = current?.email;
  const { t, locale, org } = useI18n();
  const m = t.assistant;
  const messagesRef = useMessagesRef();
  const [board, setBoard] = useState<AlertsBoard | null>(null);
  const [boardError, setBoardError] = useState<string | null>(null);
  const [withinDays, setWithinDays] = useState(ALERTS_DEFAULT_WITHIN_DAYS);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const numberFormat = org?.settings.number_format ?? "locale";
  const dateOptions = {
    format: org?.settings.date_format ?? "locale",
    locale,
    timeZone: org?.settings.time_zone ?? "UTC",
  } as const;
  const num = (value: number | string) => localizeDigits(String(value), locale);
  const amount = (value: string) => formatAmount(value, locale, numberFormat);
  const days = num(withinDays);

  // The same window drives the board and the chat context, so a card and an answer can never
  // describe two different horizons.
  const loadBoard = useCallback(() => {
    if (!email) return;
    setBoardError(null);
    alertsGet(email, withinDays)
      .then(setBoard)
      .catch((e: unknown) => setBoardError(errorText(e, messagesRef.current)));
  }, [email, withinDays, messagesRef]);
  useEffect(loadBoard, [loadBoard]);

  function changeWindow(value: number) {
    if (Number.isNaN(value)) {
      setWithinDays(ALERTS_DEFAULT_WITHIN_DAYS);
      return;
    }
    setWithinDays(Math.min(ALERTS_MAX_WITHIN_DAYS, Math.max(1, Math.trunc(value))));
  }

  async function ask(question: string, attachment: File | null = null) {
    const text = question.trim();
    if (!email || busy || (!text && !attachment)) return;
    setBusy(true);
    setDraft("");
    setFile(null);
    const id = Date.now();
    setTurns((all) => [
      ...all,
      {
        id,
        question: text || m.attachmentOnly,
        filename: attachment?.name ?? null,
        reply: null,
        failed: null,
      },
    ]);
    try {
      let reply: ChatReply;
      if (attachment) {
        const form = new FormData();
        form.set("file", attachment);
        form.set("message", text);
        form.set("within_days", String(withinDays));
        reply = await assistantChatFile(form, email);
      } else {
        reply = await assistantChat(text, email, withinDays);
      }
      setTurns((all) => all.map((turn) => (turn.id === id ? { ...turn, reply } : turn)));
    } catch (e) {
      const failure = errorText(e, messagesRef.current);
      setTurns((all) =>
        all.map((turn) => (turn.id === id ? { ...turn, failed: failure } : turn)),
      );
    } finally {
      setBusy(false);
    }
  }

  /** "due in 2 days" / "overdue by 3 days" / "waiting 9 days" — always from the stored date. */
  function when(alert: AlertItem): string | null {
    if (alert.days_remaining !== null) {
      return alert.days_remaining < 0
        ? m.overdueBy(num(Math.abs(alert.days_remaining)))
        : m.dueIn(num(alert.days_remaining));
    }
    return alert.age_days === null ? null : m.waitingFor(num(alert.age_days));
  }

  function attachmentCard(reply: ChatReply) {
    const a = reply.attachment;
    if (!a) return null;
    return (
      <div
        className="mt-2 rounded border border-slate-200 bg-slate-50 p-2 text-xs"
        data-testid="attachment-summary"
      >
        <p className="font-medium">{a.filename}</p>
        <p className="mt-1 text-slate-700">
          {a.doc_type} · {m.attachmentLines(num(a.line_count))} · {m.attachmentMethod[a.method]}
        </p>
        {a.estimated_total && (
          <p className="mt-1 text-slate-700">
            {m.attachmentTotal(amount(a.estimated_total), a.currency ?? "")}
          </p>
        )}
        <p className="mt-1 text-green-800">{m.previewOnly}</p>
        <Link href={a.href} className="mt-1 inline-block text-blue-700 underline">
          {m.openUpload}
        </Link>
      </div>
    );
  }

  function answer(reply: ChatReply) {
    return (
      <div
        className="mt-2 space-y-2"
        data-testid="answer"
        data-mode={reply.mode}
        data-grounded={reply.grounded}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={reply.mode === "ai" ? "blue" : "slate"}>{m.mode[reply.mode]}</Badge>
          <Badge tone={reply.grounded ? "green" : "amber"}>
            {reply.grounded ? m.groundedYes : m.groundedNo}
          </Badge>
          <span className="text-xs text-slate-500">
            {reply.trace.outcome === "accepted"
              ? m.trace(reply.trace.provider, reply.trace.model)
              : m.traceNone}
          </span>
        </div>
        <p className="whitespace-pre-wrap text-sm">{reply.answer}</p>
        {reply.notice && (
          <p
            role="note"
            className="rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900"
          >
            <span className="font-medium">{m.noticeTitle}: </span>
            {reply.notice}
          </p>
        )}
        {attachmentCard(reply)}
        <div className="text-xs text-slate-600">
          <p className="font-medium">{m.sources}</p>
          {reply.sources.length === 0 ? (
            <p>{m.noSources}</p>
          ) : (
            <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
              {reply.sources.map((source, index) => (
                <li key={`${source.kind}-${index}`} data-source-kind={source.kind}>
                  {source.href ? (
                    <Link className="underline" href={source.href}>
                      {source.label}
                    </Link>
                  ) : (
                    source.label
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    );
  }

  const quick = [
    m.quick.dueSoon,
    m.quick.expiring,
    m.quick.noQuotes,
    m.quick.approvals,
    m.quick.prices,
  ];

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-semibold">{m.title}</h1>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.intro}</p>
      </div>

      <section aria-labelledby="chat-h" className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 id="chat-h" className="text-lg font-semibold">
          {m.chatTitle}
        </h2>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.chatIntro}</p>

        <div className="mt-3">
          <p className="text-sm font-medium">{m.quickTitle}</p>
          <div className="mt-1 flex flex-wrap gap-2">
            {quick.map((question) => (
              <button
                key={question}
                type="button"
                disabled={busy}
                onClick={() => void ask(question)}
                className="rounded-full border border-slate-300 bg-slate-50 px-3 py-1 text-xs hover:bg-slate-100 disabled:opacity-50"
              >
                {question}
              </button>
            ))}
          </div>
        </div>

        {turns.length === 0 ? (
          <p className="mt-4 text-sm text-slate-600">{m.empty}</p>
        ) : (
          <ol className="mt-4 space-y-4" data-testid="conversation">
            {turns.map((turn) => (
              <li key={turn.id} data-testid={`turn-${turn.id}`}>
                <p className="text-sm font-medium">
                  {m.you}: {turn.question}
                  {turn.filename && (
                    <span className="ms-2 text-xs text-slate-500">({turn.filename})</span>
                  )}
                </p>
                {turn.reply ? (
                  answer(turn.reply)
                ) : turn.failed ? (
                  <p
                    role="alert"
                    className="mt-2 rounded border border-red-200 bg-red-50 p-2 text-sm text-red-900"
                  >
                    {turn.failed}
                  </p>
                ) : (
                  <p role="status" className="mt-2 text-sm text-slate-600">
                    {turn.filename ? m.attaching : m.sending}
                  </p>
                )}
              </li>
            ))}
          </ol>
        )}

        <form
          className="mt-4 space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            void ask(draft, file);
          }}
        >
          <label className="block text-sm">
            {m.question}
            <textarea
              className={`${inputClass} min-h-20`}
              maxLength={2000}
              value={draft}
              placeholder={m.placeholder}
              onChange={(e) => setDraft(e.target.value)}
            />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              className="sr-only"
              data-testid="attachment-input"
              aria-label={m.attach}
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                e.target.value = ""; // re-picking the same file must still fire a change
              }}
            />
            <button
              type="button"
              aria-label={m.attach}
              title={m.attach}
              disabled={busy}
              onClick={() => fileRef.current?.click()}
              className="rounded border border-slate-300 px-3 py-1.5 text-lg leading-none disabled:opacity-50"
            >
              +
            </button>
            {file && (
              <span className="flex items-center gap-2 rounded bg-slate-100 px-2 py-1 text-xs">
                {file.name}
                <button
                  type="button"
                  aria-label={m.attachmentRemove}
                  onClick={() => setFile(null)}
                  className="text-slate-600"
                >
                  ✕
                </button>
              </span>
            )}
            <button
              type="submit"
              disabled={busy || (!draft.trim() && !file)}
              className="rounded bg-blue-700 px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50"
            >
              {busy ? m.sending : m.send}
            </button>
            {turns.length > 0 && (
              <button
                type="button"
                disabled={busy}
                onClick={() => setTurns([])}
                className="rounded border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50"
              >
                {m.clear}
              </button>
            )}
          </div>
          <p className="text-xs text-slate-600">{file ? m.attaching : m.attachHint}</p>
        </form>
      </section>

      <section aria-labelledby="alerts-h">
        <h2 id="alerts-h" className="text-lg font-semibold">
          {m.alertsTitle}
        </h2>
        <p className="mt-1 max-w-3xl text-sm text-slate-600">{m.alertsIntro}</p>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <label className="text-sm">
            {m.window}
            <input
              type="number"
              min={1}
              max={ALERTS_MAX_WITHIN_DAYS}
              className={`${inputClass} w-24`}
              value={withinDays}
              onChange={(e) => changeWindow(Number(e.target.value))}
            />
          </label>
          <p className="text-xs text-slate-600">{m.windowHint(days)}</p>
          <button
            type="button"
            disabled={busy}
            onClick={() => void ask(m.boardQuestion(days))}
            className="ms-auto rounded border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50"
          >
            {m.askAbout}
          </button>
        </div>

        {boardError ? (
          <div className="mt-3">
            <Alert title={m.alertsFailed} message={boardError} onRetry={loadBoard} />
          </div>
        ) : !board ? (
          <p role="status" className="mt-3 text-sm">
            {m.alertsLoading}
          </p>
        ) : (
          <>
            <p className="mt-3 text-sm text-slate-700" data-testid="alerts-summary">
              {m.alertsSummary(
                num(board.counts.critical),
                num(board.counts.warning),
                num(board.counts.info),
              )}{" "}
              <span className="text-xs text-slate-500">
                {m.generatedAt(formatDate(board.generated_at, { ...dateOptions, withTime: true }))}
              </span>
            </p>
            {board.items.length === 0 ? (
              <p className="mt-2 text-sm text-slate-600">{m.alertsEmpty(num(board.within_days))}</p>
            ) : (
              <ul className="mt-3 grid gap-3 md:grid-cols-2" data-testid="alert-board">
                {board.items.map((alert) => {
                  const span = when(alert);
                  const meta = [
                    alert.counterparty,
                    span,
                    alert.due_on ? m.dueOn(formatDate(alert.due_on, dateOptions)) : null,
                    alert.amount ? `${amount(alert.amount)} ${alert.currency ?? ""}`.trim() : null,
                  ].filter(Boolean);
                  return (
                    <li
                      key={alert.id}
                      data-testid={`alert-${alert.kind}`}
                      data-severity={alert.severity}
                      className={`rounded-lg border p-3 ${SEVERITY_BORDER[alert.severity]}`}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={SEVERITY_TONE[alert.severity]}>
                          {m.severity[alert.severity]}
                        </Badge>
                        <span className="font-medium">{alert.reference}</span>
                        <span className="text-xs text-slate-700">{m.kinds[alert.kind]}</span>
                      </div>
                      <p className="mt-1 text-sm">{alert.message}</p>
                      {meta.length > 0 && (
                        <p className="mt-1 text-xs text-slate-700">{meta.join(" · ")}</p>
                      )}
                      <Link
                        href={alert.href}
                        className="mt-2 inline-block text-sm text-blue-700 underline"
                      >
                        {m.openRow}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            )}
          </>
        )}
      </section>
    </div>
  );
}
