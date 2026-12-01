/**
 * Reusable emoji reaction strip for Journal entries, Bloom Together projects, and Messages.
 */
import { useEffect, useState } from "react";
import { api, errorMessage, type ReactionCount } from "../lib/api";
import { useSession } from "../lib/session";

const EMOJIS = ["🌸", "♡", "✨", "🌿", "📷", "💫", "❤️"];

export async function addMessageHeart(messageId: number): Promise<ReactionCount[]> {
  const result = await api<{ reactions: ReactionCount[] }>("/api/reactions", {
    method: "POST",
    body: { target_type: "message", target_id: String(messageId), emoji: "❤️" },
  });
  return result.reactions;
}

export function ReactionsBar({
  targetType,
  targetId,
  initial,
  compact = false,
  toggleable = false,
}: {
  targetType: "entry" | "project" | "message" | "design";
  targetId: string | number;
  initial?: ReactionCount[];
  compact?: boolean;
  toggleable?: boolean;
}) {
  const { user, toast } = useSession();
  const [reactions, setReactions] = useState<ReactionCount[]>(initial ?? []);
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const idStr = String(targetId);

  useEffect(() => {
    if (initial) {
      setReactions(initial);
      return;
    }
    if (!user) return;
    let cancelled = false;
    api<ReactionCount[]>(`/api/reactions?target_type=${encodeURIComponent(targetType)}&target_id=${encodeURIComponent(idStr)}`)
      .then((list) => !cancelled && setReactions(list))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [user, targetType, idStr, initial]);

  if (!user) return null;

  const visibleEmojis = toggleable && !expanded
    ? reactions.filter((reaction) => reaction.count > 0).map((reaction) => reaction.emoji)
    : EMOJIS;

  const toggle = async (emoji: string) => {
    if (busy) return;
    setBusy(true);
    try {
      const current = reactions.find((reaction) => reaction.emoji === emoji);
      const res = await api<{ reactions: ReactionCount[] }>("/api/reactions", {
        method: current?.reacted ? "DELETE" : "POST",
        body: { target_type: targetType, target_id: idStr, emoji },
      });
      setReactions(res.reactions);
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`reactions-bar${compact ? " compact" : ""}`} role="group" aria-label="Reactions">
      {visibleEmojis.map((emoji) => {
        const hit = reactions.find((r) => r.emoji === emoji);
        return (
          <button
            key={emoji}
            type="button"
            className={`reaction-pill${hit?.reacted ? " active" : ""}`}
            aria-pressed={Boolean(hit?.reacted)}
            onClick={() => void toggle(emoji)}
            disabled={busy}
          >
            <span>{emoji}</span>
            {hit && hit.count > 0 && <span className="count">{hit.count}</span>}
          </button>
        );
      })}
      {toggleable && (
        <button
          type="button"
          className="reaction-toggle"
          aria-expanded={expanded}
          aria-label={expanded ? "Hide reaction options" : "Add a reaction"}
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? "Done" : "＋"}
        </button>
      )}
    </div>
  );
}
