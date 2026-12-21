"use client";

import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type Message = { role: "user" | "assistant"; content: string };
type SessionSummary = { id: string; title: string; version: number };
type Session = SessionSummary & { messages: Message[] };

const SESSIONS_URL = "/api/sessions";

async function responseError(response: Response) {
  const body = await response.json().catch(() => ({}));
  return new Error(
    typeof body.detail === "string"
      ? body.detail
      : typeof body.error === "string"
        ? body.error
        : `通信に失敗しました (${response.status})。`,
  );
}

async function fetchJSON<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(url, { ...init, cache: "no-store" });
  if (!response.ok) throw await responseError(response);
  return response.json();
}

async function streamReply(
  response: Response,
  update: (content: string) => void,
) {
  if (!response.ok) throw await responseError(response);
  if (!response.body) throw new Error("応答ストリームがありません。");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let reply = "";
  let title: string | undefined;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error("応答が途中で切断されました。");
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.startsWith("data: ")) continue;
        const data = line.slice(6);
        if (data === "[DONE]") return { reply, title };
        const event = JSON.parse(data) as {
          content?: string;
          error?: string;
          title?: string;
        };
        if (event.error) throw new Error(event.error);
        if (typeof event.title === "string") title = event.title;
        if (typeof event.content === "string") {
          reply += event.content;
          update(reply);
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function rememberSession(id: string | null) {
  const url = new URL(window.location.href);
  if (id) url.searchParams.set("session", id);
  else url.searchParams.delete("session");
  window.history.replaceState(null, "", url);
}

export default function ChatPage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [active, setActive] = useState<Session | null>(null);
  const [input, setInput] = useState("");
  const [opening, setOpening] = useState(true);
  const [pending, setPending] = useState("");
  const [streamingContent, setStreamingContent] = useState("");
  const [error, setError] = useState("");
  const busy = useRef(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function restore() {
      try {
        const available = await fetchJSON<SessionSummary[]>(SESSIONS_URL, {
          signal,
        });
        const savedID = new URL(window.location.href).searchParams.get(
          "session",
        );
        const selected =
          available.find((session) => session.id === savedID) ?? available[0];
        const session = selected
          ? await fetchJSON<Session>(`${SESSIONS_URL}/${selected.id}`, {
              signal,
            })
          : null;
        if (signal.aborted) return;
        setSessions(available);
        setActive(session);
        rememberSession(session?.id ?? null);
      } catch {
        if (!signal.aborted)
          setError(
            "保存済みの会話を読み込めませんでした。再読み込みしてください。",
          );
      } finally {
        if (!signal.aborted) setOpening(false);
      }
    }
    void restore();
    return () => controller.abort();
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [active, pending, streamingContent]);

  async function openSession(id: string) {
    if (!id || id === active?.id || opening || busy.current) return;
    busy.current = true;
    setOpening(true);
    setError("");
    try {
      const session = await fetchJSON<Session>(`${SESSIONS_URL}/${id}`);
      setActive(session);
      setInput("");
      rememberSession(id);
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : "会話を開けませんでした。",
      );
    } finally {
      setOpening(false);
      busy.current = false;
    }
  }

  function newSession() {
    if (opening || busy.current) return;
    setActive(null);
    setInput("");
    setError("");
    rememberSession(null);
  }

  async function send() {
    const text = input.trim();
    if (!text || opening || busy.current) return;
    busy.current = true;
    setPending(text);
    setInput("");
    setError("");
    let session = active;
    try {
      if (!session) {
        const summary = await fetchJSON<SessionSummary>(SESSIONS_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        session = { ...summary, messages: [] };
        setActive(session);
        setSessions((previous) => [summary, ...previous]);
        rememberSession(session.id);
      }
      const response = await fetch(`${SESSIONS_URL}/${session.id}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: text,
          expected_version: session.version,
        }),
      });
      const { reply, title } = await streamReply(response, setStreamingContent);
      const updated: Session = {
        ...session,
        title: title ?? session.title,
        version: session.version + 1,
        messages: [
          ...session.messages,
          { role: "user", content: text },
          { role: "assistant", content: reply },
        ],
      };
      setActive(updated);
      setSessions((previous) => [
        { id: updated.id, version: updated.version, title: updated.title },
        ...previous.filter((entry) => entry.id !== updated.id),
      ]);
    } catch (failure) {
      setInput(text);
      setError(
        failure instanceof Error ? failure.message : "送信できませんでした。",
      );
      if (session) {
        const latest = await fetchJSON<Session>(
          `${SESSIONS_URL}/${session.id}`,
        ).catch(() => null);
        if (latest) {
          setActive(latest);
          setSessions((previous) =>
            previous.map((entry) =>
              entry.id === latest.id
                ? {
                    id: latest.id,
                    version: latest.version,
                    title: latest.title,
                  }
                : entry,
            ),
          );
          // If the acknowledgment was lost, use the completed turn from SQLite.
          if (
            latest.version > session.version &&
            latest.messages[session.version * 2]?.content === text
          ) {
            setInput("");
            setError("");
          }
        }
      }
    } finally {
      setPending("");
      setStreamingContent("");
      busy.current = false;
    }
  }

  const disabled = opening || Boolean(pending);

  return (
    <>
      <header className="session-bar">
        <label htmlFor="sessions">会話履歴</label>
        <select
          id="sessions"
          value={active?.id ?? ""}
          disabled={disabled}
          onChange={(event) => void openSession(event.target.value)}
        >
          <option value="" disabled>
            {opening ? "読み込み中…" : "会話を選ぶ"}
          </option>
          {sessions.map((session) => (
            <option key={session.id} value={session.id}>
              {session.title}
            </option>
          ))}
        </select>
        <button type="button" onClick={newSession} disabled={disabled}>
          新しい会話
        </button>
      </header>
      <div className="messages" role="log" aria-label="メッセージ">
        {active?.messages.map((message, index) => (
          <div key={index} className={`message ${message.role}`}>
            {message.role === "assistant" ? (
              <ReactMarkdown remarkPlugins={[remarkGfm]}>
                {message.content}
              </ReactMarkdown>
            ) : (
              message.content
            )}
          </div>
        ))}
        {pending && <div className="message user">{pending}</div>}
        {pending && !streamingContent && (
          <div className="message loading">AI is thinking...</div>
        )}
        {streamingContent && (
          <div className="message assistant">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>
              {streamingContent}
            </ReactMarkdown>
          </div>
        )}
        <div className="scroll-anchor" ref={bottomRef} aria-hidden />
      </div>
      <div className="input-area">
        {error && (
          <p className="chat-error" role="alert">
            {error}
          </p>
        )}
        <form
          className="input-row"
          onSubmit={(event) => {
            event.preventDefault();
            void send();
          }}
        >
          <textarea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault();
                void send();
              }
            }}
            aria-label="メッセージを入力"
            placeholder="メッセージを入力... (Enter: 送信, Shift+Enter: 改行)"
            disabled={disabled}
            maxLength={16_000}
            rows={1}
          />
          <button
            type="submit"
            className="send-btn"
            disabled={disabled || !input.trim()}
          >
            Send
          </button>
        </form>
      </div>
    </>
  );
}
