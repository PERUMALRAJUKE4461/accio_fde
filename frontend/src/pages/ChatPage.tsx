import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../lib/api";
import { dayKeyIST, dayLabelIST, timeIST } from "../lib/format";
import type { ChatInfo, ChatMessage } from "../lib/types";

// Customer-facing chat. The token in the URL is the credential; it is never rendered on screen.
const POLL_MS = 2000;
const MAX_LEN = 1000;
const CLOSED_STATES = ["RESOLVED", "CLOSED_REFUSED", "CLOSED_ABUSE", "NO_RESPONSE"];

type Pending = { text: string; failed: boolean };

/** Merge by id so overlapping polls / the POST reply never duplicate a bubble. */
export function mergeMessages(prev: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  const seen = new Set(prev.map((m) => m.id));
  const added = incoming.filter((m) => !seen.has(m.id));
  return added.length ? [...prev, ...added].sort((a, b) => a.id - b.id) : prev;
}

export default function ChatPage() {
  const { token = "" } = useParams();
  const [info, setInfo] = useState<ChatInfo | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [state, setState] = useState("");
  const [withTeam, setWithTeam] = useState(false);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [slow, setSlow] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  // Keep the cursor in the message box like WhatsApp: on load and after every send/reply.
  // (A disabled textarea loses focus, so while sending it is read-only instead.)
  useEffect(() => {
    if (info && !pending) input.current?.focus();
  }, [info, pending]);
  const lastId = messages.length ? messages[messages.length - 1].id : 0;

  useEffect(() => {
    api<ChatInfo>(`/api/chat/${token}`)
      .then((d) => {
        setInfo(d);
        setState(d.state);
        setWithTeam(!!d.with_team);
        setMessages(d.messages);
      })
      .catch(() => setNotFound(true));
  }, [token]);

  // Poll for new messages (agent replies, reminders, operator messages).
  useEffect(() => {
    if (!info) return;
    const t = setInterval(() => {
      if (document.hidden) return;
      api<{ state: string; with_team?: boolean; messages: ChatMessage[] }>(`/api/chat/${token}/messages?after=${lastId}`)
        .then((d) => {
          setState(d.state);
          setWithTeam(!!d.with_team);
          setMessages((prev) => mergeMessages(prev, d.messages));
        })
        .catch(() => undefined); // transient; the next poll retries
    }, POLL_MS);
    return () => clearInterval(t);
  }, [info, token, lastId]);

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [messages.length, pending]);

  async function send(text: string) {
    setPending({ text, failed: false });
    setError(null);
    setSlow(false);
    const timer = setTimeout(() => setSlow(true), 5000);
    try {
      await api(`/api/chat/${token}/messages`, { method: "POST", body: { text } });
      // The POST reply has no ids; fetch the stored rows so the merge stays id-based.
      const d = await api<{ state: string; with_team?: boolean; messages: ChatMessage[] }>(`/api/chat/${token}/messages?after=${lastId}`);
      setState(d.state);
      setWithTeam(!!d.with_team);
      setMessages((prev) => mergeMessages(prev, d.messages));
      setPending(null);
    } catch {
      setPending({ text, failed: true });
      setError("Message not sent. Check your connection and try again.");
    } finally {
      clearTimeout(timer);
      setSlow(false);
    }
  }

  function submit() {
    const text = draft.trim();
    if (!text || pending || text.length > MAX_LEN) return;
    setDraft("");
    void send(text);
  }

  if (notFound) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#efeae2] p-6 text-center text-slate-700">
        <p>This chat link is not valid or has expired.</p>
      </main>
    );
  }

  const optedOut = state === "OPTED_OUT" || state === "SUPPRESSED";
  const closed = CLOSED_STATES.includes(state);
  const brand = info?.brand ?? "";
  let lastDay = "";

  return (
    <main className="mx-auto flex h-[100dvh] max-w-md flex-col bg-[#efeae2]">
      <header className="flex items-center gap-3 bg-[#075e54] px-3 py-2 text-white">
        <div aria-hidden className="flex h-9 w-9 items-center justify-center rounded-full bg-white/20 font-semibold">
          {brand.slice(0, 1).toUpperCase() || "·"}
        </div>
        <div className="min-w-0">
          <h1 className="truncate text-[15px] font-semibold">{brand ? `${brand} Delivery Help` : "Delivery Help"}</h1>
          <p className="text-xs text-white/80">
            usually replies instantly{info ? ` · AWB ${info.awb_masked}` : ""}
          </p>
        </div>
      </header>

      <section aria-label="Messages" aria-live="polite" className="font-message flex-1 space-y-1 overflow-y-auto px-3 py-3">
        {!info && <p className="py-8 text-center text-sm text-slate-600">Loading…</p>}
        {messages.map((m) => {
          const day = dayKeyIST(m.created_at);
          const sep = day !== lastDay;
          lastDay = day;
          const mine = m.sender === "customer";
          return (
            <div key={m.id}>
              {sep && (
                <div className="my-2 text-center">
                  <span className="rounded-md bg-white/80 px-2 py-0.5 text-xs text-slate-600 shadow-sm">{dayLabelIST(m.created_at)}</span>
                </div>
              )}
              <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
                <div
                  data-testid={mine ? "bubble-customer" : "bubble-agent"}
                  className={`max-w-[80%] whitespace-pre-wrap break-words rounded-lg px-2.5 py-1.5 text-[15px] shadow-sm ${mine ? "bg-[#d9fdd3]" : "bg-white"}`}
                >
                  {m.text}
                  <span className="ml-2 inline-block translate-y-1 text-[11px] text-slate-600">
                    {timeIST(m.created_at)}
                    {mine && <span aria-label="delivered"> ✓✓</span>}
                  </span>
                </div>
              </div>
            </div>
          );
        })}
        {pending && (
          <div className="flex justify-end">
            <div data-testid="bubble-pending" className={`max-w-[80%] whitespace-pre-wrap rounded-lg bg-[#d9fdd3] px-2.5 py-1.5 text-[15px] shadow-sm ${pending.failed ? "ring-1 ring-rose-400" : "opacity-80"}`}>
              {pending.text}
              <span className="ml-2 text-[11px] text-slate-600">{pending.failed ? "!" : "🕓"}</span>
            </div>
          </div>
        )}
        {pending && !pending.failed && !withTeam && (
          <div role="status" className="flex justify-start">
            <div className="rounded-lg bg-white px-3 py-1.5 text-sm text-slate-600 shadow-sm">
              {slow ? "Confirming with courier…" : "typing…"}
            </div>
          </div>
        )}
        <div ref={bottom} />
      </section>

      {error && pending?.failed && (
        <div role="alert" className="flex items-center justify-between gap-2 bg-rose-50 px-3 py-2 text-sm text-rose-800">
          {error}
          <button type="button" className="font-semibold underline" onClick={() => void send(pending.text)}>
            Retry
          </button>
        </div>
      )}
      {optedOut ? (
        <p role="status" className="bg-white px-4 py-3 text-center text-sm text-slate-600">
          You have opted out. We won't message you again about this order.
        </p>
      ) : (
        <>
          {withTeam ? (
            <p className="bg-white/70 px-4 py-1.5 text-center text-xs text-slate-600">A member of our delivery team will reply here.</p>
          ) : closed && <p className="bg-white/70 px-4 py-1.5 text-center text-xs text-slate-600">This request is complete. You can still send a message.</p>}
          <form
            className="flex items-end gap-2 bg-[#f0f2f5] px-2 py-2"
            onSubmit={(e) => {
              e.preventDefault();
              submit();
            }}
          >
            <label htmlFor="chat-input" className="sr-only">
              Type a message
            </label>
            <textarea
              id="chat-input"
              ref={input}
              rows={1}
              value={draft}
              maxLength={MAX_LEN}
              disabled={!info}
              readOnly={!!pending}
              aria-busy={!!pending}
              placeholder="Type a message"
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                // Enter sends, Shift+Enter is a newline (WhatsApp Web behaviour).
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  submit();
                }
              }}
              className="font-message max-h-32 flex-1 resize-none rounded-2xl border-0 bg-white px-3 py-2 text-[15px] focus:outline-none"
            />
            <button type="submit" aria-label="Send" disabled={!draft.trim() || !!pending} className="h-10 w-10 shrink-0 rounded-full bg-[#00a884] text-white disabled:opacity-50">
              ➤
            </button>
          </form>
        </>
      )}
    </main>
  );
}
