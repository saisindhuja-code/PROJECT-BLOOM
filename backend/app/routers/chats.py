"""Direct and group conversations."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..access import are_friends
from ..config import settings
from ..db import SessionLocal, get_db
from ..models import ChatMembership, ChatMessage, ChatThread, Media, User
from ..schemas import FlowerRecipe
from ..security import current_user, normalize_bloom_id, user_from_token
from .friends import find_by_bloom_id
from .reactions import reaction_summary

router = APIRouter(prefix="/api/chats", tags=["chats"])
ws_router = APIRouter()


class ChatSocketClient:
    def __init__(self, user: User, socket: WebSocket) -> None:
        self.user_id = user.id
        self.bloom_id = user.bloom_id
        self.display_name = user.display_name
        self.socket = socket
        self.channels: set[str] = set()


class ChatHub:
    def __init__(self) -> None:
        self.clients: dict[int, set[ChatSocketClient]] = {}
        self.channels: dict[str, set[ChatSocketClient]] = {}

    async def send(self, client: ChatSocketClient, payload: dict[str, Any]) -> None:
        try:
            await client.socket.send_text(json.dumps(payload, default=str))
        except Exception:
            pass

    async def send_to_user(self, user_id: int, payload: dict[str, Any]) -> None:
        for client in list(self.clients.get(user_id, set())):
            await self.send(client, payload)

    async def broadcast_channel(
        self,
        channel: str,
        payload: dict[str, Any],
        exclude_user_id: int | None = None,
    ) -> None:
        for client in list(self.channels.get(channel, set())):
            if exclude_user_id is None or client.user_id != exclude_user_id:
                await self.send(client, payload)

    async def subscribe(self, client: ChatSocketClient, channel: str) -> bool:
        if not channel.startswith("chat:"):
            return False
        try:
            chat_id = int(channel.removeprefix("chat:"))
        except ValueError:
            return False
        allowed = await run_in_threadpool(_can_subscribe_chat, client.user_id, chat_id)
        if not allowed:
            return False
        client.channels.add(channel)
        self.channels.setdefault(channel, set()).add(client)
        return True

    async def unsubscribe(self, client: ChatSocketClient, channel: str) -> None:
        client.channels.discard(channel)
        subscribers = self.channels.get(channel)
        if subscribers is not None:
            subscribers.discard(client)
            if not subscribers:
                del self.channels[channel]

    async def revoke_user_from_channel(self, channel: str, user_id: int) -> None:
        subscribers = self.channels.get(channel)
        if subscribers is None:
            return
        for client in list(subscribers):
            if client.user_id == user_id:
                await self.unsubscribe(client, channel)

    def connect(self, client: ChatSocketClient) -> None:
        self.clients.setdefault(client.user_id, set()).add(client)

    async def disconnect(self, client: ChatSocketClient) -> None:
        for channel in list(client.channels):
            await self.unsubscribe(client, channel)
        clients = self.clients.get(client.user_id)
        if clients is not None:
            clients.discard(client)
            if not clients:
                del self.clients[client.user_id]


chat_hub = ChatHub()


class DirectMessageIn(BaseModel):
    bloom_id: str = Field(max_length=20)


class GroupChatIn(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    member_bloom_ids: list[str] = Field(default_factory=list, max_length=12)


class ChatMessageIn(BaseModel):
    text: str = Field(default="", max_length=2000)
    flower_recipe: FlowerRecipe | None = None
    media_id: int | None = None
    journal_entry_id: int | None = None
    reply_to_id: int | None = None


class AddMemberIn(BaseModel):
    bloom_id: str = Field(max_length=20)


def _membership(db: Session, thread_id: int, user_id: int) -> ChatMembership | None:
    return db.get(ChatMembership, (thread_id, user_id))


def _ensure_studio(db: Session, viewer: User) -> ChatThread:
    thread = db.scalar(select(ChatThread).where(ChatThread.studio_key == "studio"))
    if thread is None:
        thread = ChatThread(type="studio", title="Studio Lounge", studio_key="studio")
        db.add(thread)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            thread = db.scalar(select(ChatThread).where(ChatThread.studio_key == "studio"))
            if thread is None:
                raise HTTPException(500, "Could not open Studio Lounge.")
    if _membership(db, thread.id, viewer.id) is None:
        db.add(ChatMembership(thread_id=thread.id, user_id=viewer.id))
        db.commit()
    return thread


def _can_access(thread: ChatThread, viewer: User) -> bool:
    return thread.type == "studio" or any(member.user_id == viewer.id for member in thread.memberships)


def _can_subscribe_chat(user_id: int, chat_id: int) -> bool:
    with SessionLocal() as db:
        thread = db.get(ChatThread, chat_id)
        if thread is None:
            return False
        if thread.type == "studio":
            return True
        return db.get(ChatMembership, (chat_id, user_id)) is not None


def _origin_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    host = websocket.headers.get("host", "")
    if origin.split("://", 1)[-1] == host:
        return True
    return origin in settings.allowed_origins


def _message_out(db: Session, message: ChatMessage, viewer: User) -> dict[str, Any]:
    reply = db.get(ChatMessage, message.reply_to_id) if message.reply_to_id else None
    return {
        "id": message.id,
        "chat_id": message.chat_id,
        "sender": {"bloom_id": message.sender.bloom_id, "display_name": message.sender.display_name},
        "is_you": message.sender_id == viewer.id,
        "text": message.text,
        "flower_recipe": message.flower_recipe,
        "media_id": message.media_id,
        "media_url": f"/api/media/{message.media_id}" if message.media_id else None,
        "journal_entry_id": message.journal_entry_id,
        "reply_to": (
            {
                "id": reply.id,
                "text": reply.text,
                "sender_name": reply.sender.display_name,
            }
            if reply
            else None
        ),
        "reactions": reaction_summary(db, "message", str(message.id), viewer.id),
        "created_at": message.created_at,
    }


def _thread_out(db: Session, thread: ChatThread, viewer: User) -> dict[str, Any]:
    membership = _membership(db, thread.id, viewer.id)
    last_read = membership.last_read_message_id if membership else 0
    last_message = db.scalar(
        select(ChatMessage).where(ChatMessage.chat_id == thread.id).order_by(ChatMessage.id.desc()).limit(1)
    )
    unread = db.scalar(
        select(func.count(ChatMessage.id)).where(
            ChatMessage.chat_id == thread.id,
            ChatMessage.id > last_read,
            ChatMessage.sender_id != viewer.id,
        )
    ) or 0
    members = [
        {
            "bloom_id": item.user.bloom_id,
            "display_name": item.user.display_name,
            "is_you": item.user_id == viewer.id,
        }
        for item in thread.memberships
    ]
    title = thread.title
    if thread.type == "dm":
        other = next((member for member in members if not member["is_you"]), None)
        if other:
            title = other["display_name"]
    return {
        "id": thread.id,
        "type": thread.type,
        "title": title,
        "project_id": thread.project_id,
        "members": members,
        "unread": unread,
        "last_message": _message_out(db, last_message, viewer) if last_message else None,
        "created_at": thread.created_at,
        "updated_at": thread.updated_at,
    }


def _get_accessible_thread(db: Session, chat_id: int, viewer: User) -> ChatThread:
    thread = db.get(ChatThread, chat_id)
    if thread is None or not _can_access(thread, viewer):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
    return thread


@ws_router.websocket("/api/ws")
async def chat_socket(websocket: WebSocket) -> None:
    if not _origin_allowed(websocket):
        await websocket.close(code=4003, reason="Origin not allowed")
        return

    def load_user() -> User | None:
        with SessionLocal() as db:
            user = user_from_token(db, websocket.cookies.get(settings.cookie_name))
            if user is not None:
                db.expunge_all()
            return user

    user = await run_in_threadpool(load_user)
    if user is None:
        await websocket.close(code=4003, reason="Please sign in")
        return

    await websocket.accept()
    client = ChatSocketClient(user, websocket)
    chat_hub.connect(client)
    await chat_hub.send(
        client,
        {
            "type": "welcome",
            "bloom_id": user.bloom_id,
        },
    )

    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 64 * 1024:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue

            kind = payload.get("type")
            if kind == "ping":
                await chat_hub.send(client, {"type": "pong"})
            elif kind == "subscribe" and isinstance(payload.get("channel"), str):
                channel = payload["channel"]
                if await chat_hub.subscribe(client, channel):
                    await chat_hub.send(
                        client,
                        {"type": "subscribed", "channel": channel},
                    )
            elif kind == "unsubscribe" and isinstance(payload.get("channel"), str):
                await chat_hub.unsubscribe(client, payload["channel"])
            elif kind == "typing" and isinstance(payload.get("chatId"), int):
                chat_id = payload["chatId"]
                channel = f"chat:{chat_id}"
                if channel in client.channels:
                    await chat_hub.broadcast_channel(
                        channel,
                        {
                            "type": "chat:typing",
                            "chatId": chat_id,
                            "bloom_id": user.bloom_id,
                            "display_name": user.display_name,
                            "active": bool(payload.get("active", True)),
                        },
                        exclude_user_id=user.id,
                    )
    except WebSocketDisconnect:
        pass
    finally:
        await chat_hub.disconnect(client)


@router.get("")
def list_chats(viewer: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    studio = _ensure_studio(db, viewer)
    threads = db.scalars(
        select(ChatThread)
        .outerjoin(ChatMembership, ChatMembership.thread_id == ChatThread.id)
        .where(or_(ChatThread.id == studio.id, ChatMembership.user_id == viewer.id))
        .order_by(ChatThread.updated_at.desc(), ChatThread.id.desc())
    ).unique().all()
    return [_thread_out(db, thread, viewer) for thread in threads]


@router.get("/studio")
def studio_chat(viewer: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _thread_out(db, _ensure_studio(db, viewer), viewer)


@router.post("/dm", status_code=status.HTTP_201_CREATED)
def create_dm(
    body: DirectMessageIn, viewer: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    bloom_id = normalize_bloom_id(body.bloom_id)
    other = find_by_bloom_id(db, bloom_id) if bloom_id else None
    if other is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No one with that Bloom ID.")
    if other.id == viewer.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "You can't start a DM with yourself.")
    if not are_friends(db, viewer.id, other.id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only message friends.")

    direct_key = f"{min(viewer.id, other.id)}:{max(viewer.id, other.id)}"
    thread = db.scalar(select(ChatThread).where(ChatThread.direct_key == direct_key))
    if thread is None:
        thread = ChatThread(
            type="dm",
            title=other.display_name,
            created_by=viewer.id,
            direct_key=direct_key,
        )
        db.add(thread)
        try:
            db.flush()
            db.add_all(
                [
                    ChatMembership(thread_id=thread.id, user_id=viewer.id),
                    ChatMembership(thread_id=thread.id, user_id=other.id),
                ]
            )
            db.commit()
        except IntegrityError:
            db.rollback()
            thread = db.scalar(select(ChatThread).where(ChatThread.direct_key == direct_key))
            if thread is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Could not open this chat. Please try again.")
    return _thread_out(db, thread, viewer)


@router.post("/group", status_code=status.HTTP_201_CREATED)
def create_group(
    body: GroupChatIn, viewer: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    title = " ".join(body.title.split())
    if not title:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Please name the group chat.")

    member_ids = {viewer.id}
    for raw_id in body.member_bloom_ids:
        norm = normalize_bloom_id(raw_id)
        other = find_by_bloom_id(db, norm) if norm else None
        if other is None or other.id == viewer.id:
            continue
        if not are_friends(db, viewer.id, other.id):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"You can only add friends to group chats ({other.display_name} is not a friend yet).",
            )
        member_ids.add(other.id)

    now = datetime.now(timezone.utc)
    thread = ChatThread(type="group", title=title, created_by=viewer.id, created_at=now, updated_at=now)
    db.add(thread)
    db.flush()
    db.add_all(ChatMembership(thread_id=thread.id, user_id=user_id) for user_id in member_ids)
    db.commit()
    return _thread_out(db, thread, viewer)


@router.get("/{chat_id}/messages")
def list_messages(
    chat_id: int, viewer: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    thread = _get_accessible_thread(db, chat_id, viewer)
    messages = db.scalars(
        select(ChatMessage).where(ChatMessage.chat_id == thread.id).order_by(ChatMessage.id.desc()).limit(150)
    ).all()
    return [_message_out(db, message, viewer) for message in reversed(messages)]


@router.post("/{chat_id}/messages", status_code=status.HTTP_201_CREATED)
async def send_message(
    chat_id: int,
    body: ChatMessageIn,
    viewer: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    thread = _get_accessible_thread(db, chat_id, viewer)
    text = body.text.strip()
    if not text and body.flower_recipe is None and body.media_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Message cannot be empty.")

    media_id = body.media_id
    if media_id is not None:
        owned_media = db.scalar(select(Media.id).where(Media.id == media_id, Media.owner_id == viewer.id))
        if owned_media is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found.")

    reply_to_id = body.reply_to_id
    if reply_to_id is not None:
        reply = db.scalar(
            select(ChatMessage.id).where(ChatMessage.id == reply_to_id, ChatMessage.chat_id == thread.id)
        )
        if reply is None:
            reply_to_id = None

    message = ChatMessage(
        chat_id=thread.id,
        sender_id=viewer.id,
        text=text,
        flower_recipe=body.flower_recipe.model_dump(mode="json") if body.flower_recipe else None,
        media_id=media_id,
        journal_entry_id=body.journal_entry_id,
        reply_to_id=reply_to_id,
    )
    db.add(message)
    thread.updated_at = datetime.now(timezone.utc)
    db.flush()
    membership = _membership(db, thread.id, viewer.id)
    if membership is not None:
        membership.last_read_message_id = message.id
    db.commit()
    base_out = _message_out(db, message, viewer)
    recipient_out = {**base_out, "is_you": False}
    await chat_hub.broadcast_channel(
        f"chat:{thread.id}",
        {"type": "chat:message", "chatId": thread.id, "message": recipient_out},
        exclude_user_id=viewer.id,
    )
    if thread.type != "studio":
        for member in thread.memberships:
            if member.user_id == viewer.id:
                continue
            await chat_hub.send_to_user(
                member.user_id,
                {
                    "type": "chat:notify",
                    "chatId": thread.id,
                    "message": recipient_out,
                },
            )
    return base_out


@router.post("/{chat_id}/read")
async def mark_read(chat_id: int, viewer: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    thread = _get_accessible_thread(db, chat_id, viewer)
    last_id = db.scalar(
        select(func.max(ChatMessage.id)).where(ChatMessage.chat_id == thread.id)
    ) or 0
    membership = _membership(db, thread.id, viewer.id)
    if membership is not None:
        membership.last_read_message_id = last_id
        db.commit()
    await chat_hub.broadcast_channel(
        f"chat:{thread.id}",
        {
            "type": "chat:read",
            "chatId": thread.id,
            "bloom_id": viewer.bloom_id,
            "last_read_id": last_id,
        },
        exclude_user_id=viewer.id,
    )
    return {"ok": True, "last_read_id": last_id}


@router.post("/{chat_id}/members")
def add_member(
    chat_id: int,
    body: AddMemberIn,
    viewer: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    thread = db.get(ChatThread, chat_id)
    if thread is None or thread.type != "group" or _membership(db, chat_id, viewer.id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group chat not found.")
    norm = normalize_bloom_id(body.bloom_id)
    other = find_by_bloom_id(db, norm) if norm else None
    if other is None or not are_friends(db, viewer.id, other.id):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "You can only add friends to this group.")
    if _membership(db, thread.id, other.id) is None:
        db.add(ChatMembership(thread_id=thread.id, user_id=other.id))
        db.commit()
    return _thread_out(db, thread, viewer)


@router.delete("/{chat_id}/members/{bloom_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    chat_id: int,
    bloom_id: str,
    viewer: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    thread = db.get(ChatThread, chat_id)
    if thread is None or thread.type != "group" or _membership(db, chat_id, viewer.id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Group chat not found.")
    norm = normalize_bloom_id(bloom_id)
    other = find_by_bloom_id(db, norm) if norm else None
    if other is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found.")
    if other.id != viewer.id and thread.created_by != viewer.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the group creator can remove others.")
    membership = _membership(db, thread.id, other.id)
    if membership is not None:
        db.delete(membership)
        db.commit()
        await chat_hub.revoke_user_from_channel(f"chat:{thread.id}", other.id)
