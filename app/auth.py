"""Accounts, passwords, bearer tokens, and the checks that protect each route."""
import asyncio
import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Request, Response
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field

from . import db
from .config import IS_PRODUCTION
from .errors import AppError
from .geo import AREAS, find_area, normalise_city
from .guardrails import Diet, normalise_allergens
from .models import User

SESSION_COOKIE = "twiggy_session"
TOKEN_DAYS = {"session": 30, "mcp": 1}
EVAL_TOKEN_DAYS = 60  # test users have no login to create a new token with, and hold no personal data


# ---------- passwords ----------
def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def _hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_scrypt(password, salt).hex()}"


# In a thread, because hashing is slow on purpose and must not block other requests.
async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hash, password)


async def verify_password(password: str, stored: str) -> bool:
    salt, expected = (bytes.fromhex(part) for part in stored.split(":"))
    return hmac.compare_digest(await asyncio.to_thread(_scrypt, password, salt), expected)


# ---------- tokens ----------
def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_token(user_id: str, kind: str, days: int | None = None) -> str:
    """Only the hash is stored, so a leaked database does not leak logins."""
    token = f"twg_{secrets.token_urlsafe(32)}"
    await db.fetch("INSERT INTO auth_tokens (token_hash, user_id, kind, expires_at) VALUES ($1, $2, $3, $4)",
                   _sha256(token), user_id, kind, datetime.now(UTC) + timedelta(days=days or TOKEN_DAYS[kind]))
    return token


async def revoke_token(token: str):
    await db.fetch("DELETE FROM auth_tokens WHERE token_hash = $1", _sha256(token))


async def count_mcp_tokens(user_id: str) -> int:
    rows = await db.fetch(
        "SELECT count(*) AS n FROM auth_tokens WHERE user_id = $1 AND kind = 'mcp' AND expires_at > now()", user_id)
    return rows[0]["n"]


async def revoke_mcp_tokens(user_id: str):
    """Disconnects every assistant at once. Every request looks the token up, so this works immediately."""
    await db.fetch("DELETE FROM auth_tokens WHERE user_id = $1 AND kind = 'mcp'", user_id)


def to_user(row) -> User:
    return User(**{name: row[name] for name in User.model_fields})


@dataclass
class Session:
    user: User
    token: str
    kind: str  # "session" for the website, "mcp" for assistants


async def session_for(token: str | None) -> Session:
    rows = await db.fetch(
        """SELECT u.*, t.kind FROM auth_tokens t JOIN users u ON u.id = t.user_id
           WHERE t.token_hash = $1 AND t.expires_at > now()""", _sha256(token)) if token else []
    if not rows:
        raise AppError("UNAUTHORIZED", "Missing, invalid or expired token.", 401)
    return Session(to_user(rows[0]), token, rows[0]["kind"])


# ---------- input ----------
def _served_city(value: str) -> str:
    city = normalise_city(value)
    if not city:
        raise ValueError(f"Twiggy delivers in {', '.join(AREAS)}")
    return city


def _clean(value):
    return value.strip().lower() if isinstance(value, str) else value


City = Annotated[str, AfterValidator(_served_city)]
Allergens = Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=20),
                      AfterValidator(normalise_allergens)]
DietField = Annotated[Diet, BeforeValidator(_clean)]
Budget = Annotated[int, Field(gt=0, le=100_000)]


class Profile(BaseModel):
    model_config = {"str_strip_whitespace": True}
    name: str = Field(min_length=1, max_length=60)
    city: City
    area: str | None = Field(None, max_length=60)
    address: str = Field(min_length=3, max_length=200)
    diet: DietField
    allergens: Allergens = []
    budget: Budget = 500


class Signup(Profile):
    email: Annotated[str, BeforeValidator(_clean), Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
    password: str = Field(min_length=8, max_length=200)


class Login(BaseModel):
    email: Annotated[str, BeforeValidator(_clean)]
    password: str = Field(max_length=200)


class EvalProfile(BaseModel):
    """Contract for the graders' automated tests: POST /api/eval/token."""
    diet: DietField = "nonveg"
    allergens: Allergens = []
    city: City = "Bengaluru"
    budget: Budget = 500


# ---------- accounts ----------
async def _insert_user(profile: Profile, email: str | None = None, password_hash: str | None = None) -> User:
    area, lat, lng = find_area(profile.city, profile.area)
    rows = await db.fetch(
        """INSERT INTO users (id, email, password_hash, name, city, address, lat, lng, diet, allergens, budget)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
           ON CONFLICT (email) DO NOTHING RETURNING *""",
        str(uuid.uuid4()), email, password_hash, profile.name, profile.city,
        f"{profile.address}, {area}, {profile.city}", lat, lng, profile.diet, profile.allergens, profile.budget)
    if not rows:
        raise AppError("EMAIL_TAKEN", "An account with this email already exists.", 409)
    return to_user(rows[0])


async def signup(form: Signup) -> User:
    return await _insert_user(form, form.email, await hash_password(form.password))


async def create_eval_user(profile: EvalProfile) -> User:
    return await _insert_user(Profile(name="Eval user", address="Test address", **profile.model_dump()))


_DUMMY_HASH = _hash("not-a-real-password")


async def login(email: str, password: str) -> User:
    rows = await db.fetch("SELECT * FROM users WHERE email = $1", email)
    # Always do the same work, so response time does not reveal which emails exist.
    stored = rows[0]["password_hash"] if rows else _DUMMY_HASH
    if not await verify_password(password, stored) or not rows:
        raise AppError("BAD_LOGIN", "Wrong email or password.", 401)
    return to_user(rows[0])


async def update_profile(user: User, form: Profile) -> User:
    area, lat, lng = find_area(form.city, form.area)
    # The form sends back the full stored address; strip the suffix so it is not added twice.
    street = re.sub(rf", [^,]+, ({'|'.join(AREAS)})$", "", form.address)
    rows = await db.fetch(
        """UPDATE users SET name = $2, city = $3, address = $4, lat = $5, lng = $6,
                            diet = $7, allergens = $8, budget = $9 WHERE id = $1 RETURNING *""",
        user.id, form.name, form.city, f"{street}, {area}, {form.city}", lat, lng,
        form.diet, form.allergens, form.budget)
    return to_user(rows[0])


# ---------- route checks ----------
def bearer_token(request: Request) -> str | None:
    match = re.fullmatch(r"Bearer\s+(\S+)", request.headers.get("authorization", "").strip(), re.I)
    return match[1] if match else None


async def require_user(request: Request) -> Session:
    """Website and REST: a bearer token or the session cookie. /mcp accepts only the bearer token."""
    return await session_for(bearer_token(request) or request.cookies.get(SESSION_COOKIE))


async def require_website(session: Annotated[Session, Depends(require_user)]) -> Session:
    """Changing a profile changes the safety rules, so an assistant's MCP token may not do it."""
    if session.kind != "session":
        raise AppError("SESSION_REQUIRED", "Log in on the Twiggy website to do this.", 403)
    return session


def set_session_cookie(response: Response, token: str):
    response.set_cookie(SESSION_COOKIE, token, max_age=TOKEN_DAYS["session"] * 86_400, path="/",
                        httponly=True, samesite="lax", secure=IS_PRODUCTION)
