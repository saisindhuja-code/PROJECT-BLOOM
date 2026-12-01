"""Reactions for messages and other visible Bloom content."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..access import active_membership, not_found
from ..db import get_db
from ..models import ChatMembership, ChatMessage, ChatThread, FlowerDesign, JournalEntry, Project, Reaction, User
from ..security import current_user

router = APIRouter(prefix="/api/reactions", tags=["reactions"])

ReactionTarget = Literal["entry", "project", "message", "design"]
ALLOWED_EMOJIS = {"🌸", "♡", "✨", "🌿", "📷", "💫", "❤️"}


class ReactionIn(BaseModel):
    target_type: ReactionTarget
    target_id: str = Field(min_length=1, max_length=32, pattern=r"^[1-9]\d*$")
    emoji: str = Field(min_length=1, max_length=16)


def reaction_summary(db: Session, target_type: str, target_id: str, viewer_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        select(
            Reaction.emoji,
            func.count(Reaction.id),
            func.max(case((Reaction.user_id == viewer_id, 1), else_=0)),
        )
        .where(Reaction.target_type == target_type, Reaction.target_id == target_id)
        .group_by(Reaction.emoji)
        .order_by(Reaction.emoji)
    ).all()
    return [{"emoji": emoji, "count": count, "reacted": bool(reacted)} for emoji, count, reacted in rows]


def _accessible_target(
    db: Session,
    target_type: ReactionTarget,
    target_id: str,
    user: User,
) -> ChatMessage | None:
    try:
        numeric_id = int(target_id)
    except ValueError as exc:
        raise not_found("That reaction target") from exc

    if numeric_id < 1:
        raise not_found("That reaction target")

    if target_type == "message":
        message = db.get(ChatMessage, numeric_id)
        thread = db.get(ChatThread, message.chat_id) if message else None
        if (
            message is None
            or thread is None
            or (thread.type != "studio" and db.get(ChatMembership, (thread.id, user.id)) is None)
        ):
            raise not_found("That reaction target")
        return message

    if target_type == "entry":
        entry = db.get(JournalEntry, numeric_id)
        if entry is None:
            raise not_found("That reaction target")
        if entry.owner_id != user.id:
            if (
                entry.project_id is None
                or active_membership(db, entry.project_id, user.id) is None
                or active_membership(db, entry.project_id, entry.owner_id) is None
            ):
                raise not_found("That reaction target")
        return None

    if target_type == "project":
        project = db.get(Project, numeric_id)
        if project is None or active_membership(db, numeric_id, user.id) is None:
            raise not_found("That reaction target")
        return None

    design = db.get(FlowerDesign, numeric_id)
    if design is None or design.owner_id != user.id:
        raise not_found("That reaction target")
    return None


def _validate_reaction(db: Session, target_type: ReactionTarget, target_id: str, user: User) -> None:
    _accessible_target(db, target_type, target_id, user)


def _validate_emoji(emoji: str) -> None:
    if emoji not in ALLOWED_EMOJIS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unsupported reaction emoji.")


async def _broadcast_message_reactions(db: Session, message: ChatMessage, actor_id: int) -> None:
    from .chats import chat_hub

    await chat_hub.broadcast_channel(
        f"chat:{message.chat_id}",
        {
            "type": "chat:reaction",
            "chatId": message.chat_id,
            "messageId": message.id,
            "reactions": [
                {"emoji": item["emoji"], "count": item["count"]}
                for item in reaction_summary(db, "message", str(message.id), actor_id)
            ],
        },
        exclude_user_id=actor_id,
    )


@router.get("")
def list_reactions(
    target_type: ReactionTarget = Query(),
    target_id: str = Query(min_length=1, max_length=32, pattern=r"^[1-9]\d*$"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    _validate_reaction(db, target_type, target_id, user)
    return reaction_summary(db, target_type, target_id, user.id)


@router.post("", status_code=status.HTTP_200_OK)
async def add_reaction(
    body: ReactionIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _validate_emoji(body.emoji)
    message = _accessible_target(db, body.target_type, body.target_id, user)
    existing = db.scalar(
        select(Reaction).where(
            Reaction.target_type == body.target_type,
            Reaction.target_id == body.target_id,
            Reaction.user_id == user.id,
            Reaction.emoji == body.emoji,
        )
    )
    added = existing is None
    if existing is None:
        db.add(
            Reaction(
                target_type=body.target_type,
                target_id=body.target_id,
                user_id=user.id,
                emoji=body.emoji,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(Reaction).where(
                    Reaction.target_type == body.target_type,
                    Reaction.target_id == body.target_id,
                    Reaction.user_id == user.id,
                    Reaction.emoji == body.emoji,
                )
            )
            if existing is None:
                raise
            added = False

    summaries = reaction_summary(db, body.target_type, body.target_id, user.id)
    if added and message is not None:
        await _broadcast_message_reactions(db, message, user.id)
    return {"added": added, "reactions": summaries}


@router.delete("")
async def remove_reaction(
    body: ReactionIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _validate_emoji(body.emoji)
    message = _accessible_target(db, body.target_type, body.target_id, user)
    reaction = db.scalar(
        select(Reaction).where(
            Reaction.target_type == body.target_type,
            Reaction.target_id == body.target_id,
            Reaction.user_id == user.id,
            Reaction.emoji == body.emoji,
        )
    )
    removed = reaction is not None
    if reaction is not None:
        db.delete(reaction)
        db.commit()
        if message is not None:
            await _broadcast_message_reactions(db, message, user.id)
    return {
        "removed": removed,
        "reactions": reaction_summary(db, body.target_type, body.target_id, user.id),
    }
