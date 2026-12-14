"""Accounts: sign up, sign in, sign out, profile."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from urllib.parse import urlparse

import jwt
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..access import require_owned_media
from ..config import settings
from ..db import get_db
from ..models import User
from ..schemas import GoogleLoginIn, LoginIn, NeonLoginIn, ProfileUpdate, RegisterIn, UserOut
from ..security import (
    burn_password_check,
    check_login_rate,
    clear_session_cookie,
    current_user,
    hash_password,
    new_bloom_id,
    set_session_cookie,
    user_from_token,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def verify_google_credential(credential: str) -> dict[str, object]:
    if not settings.google_client_id:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in is not configured.")
    try:
        return id_token.verify_oauth2_token(credential, GoogleRequest(), settings.google_client_id)
    except (ValueError, GoogleAuthError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Google sign-in could not be verified.") from None


@lru_cache(maxsize=4)
def _neon_jwks_client(jwks_url: str) -> jwt.PyJWKClient:
    # Keys are cached in memory; PyJWKClient refetches when it sees an unknown key id.
    return jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=3600, timeout=10)


def verify_neon_token(token: str) -> dict[str, object]:
    """Verify a Neon Auth JWT (EdDSA) against the branch's JWKS and issuer."""
    if not settings.neon_auth_base_url or not settings.neon_auth_jwks_url:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Email sign-in is not configured.")
    base = urlparse(settings.neon_auth_base_url)
    issuer = f"{base.scheme}://{base.netloc}"
    try:
        signing_key = _neon_jwks_client(settings.neon_auth_jwks_url).get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["EdDSA"],
            issuer=issuer,
            leeway=30,
            options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
        )
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Can't reach Neon Auth right now. Try again.") from None
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your sign-in could not be verified.") from None


def _external_user(db: Session, column, external_id: str, username_prefix: str, display_name: str) -> User:
    """Find the Bloom account linked to an outside identity, creating it on first sign-in."""
    user = db.scalar(select(User).where(column == external_id))
    if user is not None:
        return user
    user = User(
        bloom_id=new_bloom_id(),
        username=f"{username_prefix}{hashlib.sha256(external_id.encode()).hexdigest()[:20]}",
        display_name=display_name,
        password_hash=None,
        **{column.key: external_id},
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        user = db.scalar(select(User).where(column == external_id))
        if user is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Could not create your Bloom account. Please try again.",
            ) from error
    return user


def user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        bloom_id=user.bloom_id,
        username=user.username,
        display_name=user.display_name,
        bio=user.bio,
        favorite_word=user.favorite_word,
        avatar_recipe=user.avatar_recipe,
        avatar_media_id=user.avatar_media_id,
        avatar_url=f"/api/media/{user.avatar_media_id}" if user.avatar_media_id is not None else None,
        privacy={
            "profile_visibility": user.profile_visibility,
            "allow_dm_from": user.allow_dm_from,
            "discoverable": user.discoverable,
            "show_online": user.show_online,
        },
        created_at=user.created_at,
    )


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)) -> UserOut:
    check_login_rate(request)
    if db.scalar(select(User.id).where(User.username == body.username)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "That username is taken.")
    for _ in range(10):  # Bloom IDs are random; retry on the rare collision
        user = User(
            bloom_id=new_bloom_id(),
            username=body.username,
            display_name=body.display_name,
            password_hash=hash_password(body.password),
        )
        db.add(user)
        try:
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            if db.scalar(select(User.id).where(User.username == body.username)) is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "That username is taken.") from None
    else:  # pragma: no cover
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Could not create a Bloom ID. Try again.")
    set_session_cookie(response, user.id)
    return user_out(user)


@router.post("/login", response_model=UserOut)
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> UserOut:
    check_login_rate(request)
    user = db.scalar(select(User).where(User.username == body.username.strip().lower()))
    if user is None:
        burn_password_check(body.password)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That username and password don't match.")
    if not user.password_hash or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That username and password don't match.")
    set_session_cookie(response, user.id)
    return user_out(user)


@router.post("/google", response_model=UserOut)
def google_login(
    body: GoogleLoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> UserOut:
    check_login_rate(request)
    identity = verify_google_credential(body.credential)
    google_sub = str(identity.get("sub", "")).strip()
    email = str(identity.get("email", "")).strip()
    if not google_sub or not email or identity.get("email_verified") is not True:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Use a Google account with a verified email address.")

    display_name = str(identity.get("name") or email.partition("@")[0]).strip()[:48] or "Bloom friend"
    user = _external_user(db, User.google_sub, google_sub, "g", display_name)
    set_session_cookie(response, user.id)
    return user_out(user)


@router.post("/neon", response_model=UserOut)
def neon_login(
    body: NeonLoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> UserOut:
    """Exchange a Neon Auth JWT (email sign-up / sign-in in the browser) for a Bloom session."""
    check_login_rate(request)
    claims = verify_neon_token(body.token)
    neon_id = str(claims.get("sub", "")).strip()
    if not neon_id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your sign-in could not be verified.")
    email = str(claims.get("email") or "").strip()
    display_name = " ".join(str(claims.get("name") or email.partition("@")[0]).split())[:48] or "Bloom friend"
    user = _external_user(db, User.neon_auth_id, neon_id, "n", display_name)
    set_session_cookie(response, user.id)
    return user_out(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> Response:
    clear_session_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/session")
def session(request: Request, db: Session = Depends(get_db)) -> dict[str, UserOut | None]:
    """Who is signed in (or null). Never errors, so the app can check quietly on load."""
    user = user_from_token(db, request.cookies.get(settings.cookie_name))
    return {"user": user_out(user) if user else None}


@router.get("/config")
def auth_config() -> dict[str, str | None]:
    return {
        "google_client_id": settings.google_client_id or None,
        # Public Neon Auth URL for the browser SDK (not a secret).
        "neon_auth_url": settings.neon_auth_base_url or None,
    }


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)) -> UserOut:
    return user_out(user)


@router.patch("/me", response_model=UserOut)
def update_me(body: ProfileUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)) -> UserOut:
    fields = body.model_fields_set
    if body.avatar_recipe is not None and body.avatar_media_id is not None:
        raise HTTPException(422, "Choose either a flower emblem or a profile photo.")
    if body.display_name is not None:
        user.display_name = " ".join(body.display_name.split())
    if body.bio is not None:
        user.bio = body.bio.strip()
    if body.favorite_word is not None:
        user.favorite_word = body.favorite_word.strip()
    if "avatar_recipe" in fields:
        user.avatar_recipe = body.avatar_recipe.model_dump() if body.avatar_recipe is not None else None
        if body.avatar_recipe is not None:
            user.avatar_media_id = None
    if "avatar_media_id" in fields:
        if body.avatar_media_id is not None:
            media = require_owned_media(db, body.avatar_media_id, user)
            if media is None or media.kind != "avatar":
                raise HTTPException(422, "Choose a profile photo uploaded for your account.")
            user.avatar_recipe = None
        user.avatar_media_id = body.avatar_media_id
    if body.privacy is not None:
        for field in body.privacy.model_fields_set:
            value = getattr(body.privacy, field)
            if value is not None:
                setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return user_out(user)
