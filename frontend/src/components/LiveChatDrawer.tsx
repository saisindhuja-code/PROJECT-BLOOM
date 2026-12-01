import { useEffect, useRef, useState } from "react";
import { addMessageHeart, ReactionsBar } from "./ReactionsBar";
import { IconChat, IconSend, IconX } from "./Icons";
import { Loading, formatDate } from "./ui";
import { api, errorMessage, type ChatMessage, type ChatThread } from "../lib/api";
import { useSession } from "../lib/session";

export function LiveChatDrawer({
  friendBloomId,
  friendName,
  onClose,
}: {
  friendBloomId: string;
  friendName: string;
  onClose: () => void;
}) {
  const { user, toast, ws } = useSession();
  const [chatId, setChatId] = useState<number | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const streamRef = useRef<HTMLDivElement>(null);
  const pollErrorShown = useRef(false);

  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    const openChat = async () => {
      try {
        const thread = await api<ChatThread>("/api/chats/dm", { body: { bloom_id: friendBloomId } });
        const list = await api<ChatMessage[]>(`/api/chats/${thread.id}/messages`);
        if (cancelled) return;
        setChatId(thread.id);
        setMessages(list);
        await api(`/api/chats/${thread.id}/read`, { method: "POST" });
      } catch (e) {
        if (!cancelled) {
          setError(errorMessage(e));
          toast(errorMessage(e), "error");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void openChat();
    return () => {
      cancelled = true;
    };
  }, [friendBloomId, toast, user]);

  useEffect(() => {
    if (chatId === null) return;
    const channel = `chat:${chatId}`;
    ws.subscribe(channel);
    const off = ws.onEvent((event) => {
      if (event.chatId !== chatId) return;
      if (event.type === "chat:message" && event.message) {
        const incoming = event.message as ChatMessage;
        setMessages((list) => (list.some((message) => message.id === incoming.id) ? list : [...list, incoming]));
        void api(`/api/chats/${chatId}/read`, { method: "POST" }).catch((e) => toast(errorMessage(e), "error"));
      } else if (event.type === "chat:reaction") {
        const messageId = Number(event.messageId);
        const updated = event.reactions as Array<{ emoji: string; count: number }> | undefined;
        if (updated) {
          setMessages((list) =>
            list.map((message) =>
              message.id === messageId
                ? {
                    ...message,
                    reactions: updated.map((reaction) => ({
                      ...reaction,
                      reacted: message.reactions.some((current) => current.emoji === reaction.emoji && current.reacted),
                    })),
                  }
                : message,
            ),
          );
        }
      }
    });

    const poll = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      void api<ChatMessage[]>(`/api/chats/${chatId}/messages`)
        .then((list) => {
          pollErrorShown.current = false;
          setMessages(list);
        })
        .catch((e) => {
          if (!pollErrorShown.current) {
            pollErrorShown.current = true;
            toast(errorMessage(e), "error");
          }
        });
    }, 5000);

    return () => {
      ws.unsubscribe(channel);
      off();
      window.clearInterval(poll);
    };
  }, [chatId, toast, ws]);

  useEffect(() => {
    const stream = streamRef.current;
    if (stream) stream.scrollTop = stream.scrollHeight;
  }, [messages]);

  const send = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const text = draft.trim();
    if (chatId === null || !text || sending) return;
    setSending(true);
    try {
      const sent = await api<ChatMessage>(`/api/chats/${chatId}/messages`, { body: { text } });
      setMessages((list) => (list.some((message) => message.id === sent.id) ? list : [...list, sent]));
      setDraft("");
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setSending(false);
    }
  };

  const heartMessage = async (messageId: number) => {
    try {
      const reactions = await addMessageHeart(messageId);
      setMessages((list) => list.map((message) => (message.id === messageId ? { ...message, reactions } : message)));
    } catch (e) {
      toast(errorMessage(e), "error");
    }
  };

  return (
    <aside className="live-chat-drawer" role="dialog" aria-label={`Chat with ${friendName}`}>
      <header className="live-chat-head">
        <div>
          <p className="eyebrow"><IconChat /> Live chat</p>
          <h2>{friendName}</h2>
        </div>
        <button type="button" className="btn icon quiet" onClick={onClose} aria-label="Close chat">
          <IconX />
        </button>
      </header>
      <div className="live-chat-stream" ref={streamRef} aria-live="polite">
        {loading ? (
          <Loading label="Opening chat" />
        ) : error ? (
          <p className="notice error">{error}</p>
        ) : messages.length === 0 ? (
          <p className="muted small live-chat-empty">Say hello while you bloom together.</p>
        ) : (
          messages.map((message) => (
            <article
              key={message.id}
              className={`chat-bubble live-chat-bubble${message.is_you ? " you" : ""}`}
              onDoubleClick={(event) => {
                if ((event.target as HTMLElement).closest("button, a, input, textarea")) return;
                void heartMessage(message.id);
              }}
            >
              <div className="bubble-head">
                <strong>{message.is_you ? "You" : message.sender.display_name}</strong>
                <span className="muted small">{formatDate(message.created_at)}</span>
              </div>
              {message.text && <p className="bubble-text">{message.text}</p>}
              <ReactionsBar targetType="message" targetId={message.id} initial={message.reactions} compact toggleable />
            </article>
          ))
        )}
      </div>
      <form className="live-chat-composer" onSubmit={(event) => void send(event)}>
        <input
          type="text"
          value={draft}
          maxLength={4000}
          placeholder="Write a message…"
          aria-label="Write a message"
          onChange={(event) => setDraft(event.target.value)}
          disabled={loading || Boolean(error)}
        />
        <button type="submit" className="btn primary small" aria-label="Send message" disabled={sending || !draft.trim() || chatId === null}>
          <IconSend />
        </button>
      </form>
    </aside>
  );
}
