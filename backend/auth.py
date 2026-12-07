"""Supabase Auth bridge for UniCompute's own users (not dashboard operators)."""

from collections.abc import Callable
from dataclasses import dataclass, field
from os import getenv
import re
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

# The issuer is trusted configuration, never taken from an unverified token.
_ORIGIN = re.compile(r"https://[a-z0-9]{20}\.supabase\.co")
_PUBLISHABLE_KEY = re.compile(r"sb_publishable_[A-Za-z0-9_-]+")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]+")
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_BEARER = HTTPBearer(auto_error=False)


def _failure(status: int, detail: str) -> HTTPException:
    headers = dict(_NO_STORE)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return HTTPException(status, detail, headers=headers)


def _unavailable() -> HTTPException:
    return _failure(503, "Authentication is unavailable.")


def _unauthorized() -> HTTPException:
    return _failure(401, "Invalid or missing credentials.")


class _AuthRoute(APIRoute):
    """Never echo credentials in request-validation errors."""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()

        async def validate(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                raise _failure(422, "Invalid authentication request.") from None

        return validate


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    email: str | None = None
    name: str | None = None


class PasswordCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: SecretStr

    def provider_body(self) -> dict[str, str]:
        email = self.email.strip()
        password = self.password.get_secret_value()
        if len(email) > 254 or not _EMAIL.fullmatch(email) or not 1 <= len(password) <= 1024:
            raise _failure(422, "Invalid email or password.")
        return {"email": email, "password": password}


class RefreshCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh_token: SecretStr


class Session(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"]
    expires_in: int


class SignupResult(BaseModel):
    session: Session | None = None
    email_confirmation_required: bool


def _valid_token(token: str) -> bool:
    return 0 < len(token) <= 16_384 and _TOKEN.fullmatch(token) is not None


def _object(response: httpx.Response) -> dict:
    try:
        result = response.json()
    except ValueError:
        raise _unavailable() from None
    if not isinstance(result, dict):
        raise _unavailable()
    return result


def _session(data: dict) -> Session:
    try:
        session = Session.model_validate(data, strict=True)
    except ValidationError:
        raise _unavailable() from None
    if (
        session.expires_in <= 0
        or not _valid_token(session.access_token)
        or not _valid_token(session.refresh_token)
    ):
        raise _unavailable()
    return session


@dataclass(frozen=True)
class SupabaseAuth:
    origin: str
    publishable_key: str = field(repr=False)
    # Optional transport is used only when injecting deterministic test doubles.
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not _ORIGIN.fullmatch(self.origin) or not _PUBLISHABLE_KEY.fullmatch(self.publishable_key):
            raise _unavailable()

    @property
    def issuer(self) -> str:
        return f"{self.origin}/auth/v1"

    def _request(
        self, method: str, route: str, *, bearer: str | None = None, **options
    ) -> httpx.Response:
        headers = {"apikey": self.publishable_key, "Accept": "application/json"}
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            with httpx.Client(
                timeout=httpx.Timeout(15.0, connect=8.0),
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                result = client.request(method, f"{self.issuer}/{route}", headers=headers, **options)
        except httpx.HTTPError:
            raise _unavailable() from None
        if result.status_code == 429:
            raise _failure(429, "Too many authentication requests. Try again later.")
        if result.status_code >= 500 or result.is_redirect:
            raise _unavailable()
        return result

    def identity(self, bearer: str) -> Identity:
        response = self._request("GET", "user", bearer=bearer)
        if response.status_code in {400, 401, 403}:
            raise _unauthorized()
        if not response.is_success:
            raise _unavailable()
        data = _object(response)
        if data.get("role") != "authenticated" or data.get("is_anonymous", False) is not False:
            raise _unauthorized()
        try:
            subject = str(UUID(data["id"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise _unavailable() from None
        metadata = data.get("user_metadata")
        name = metadata.get("full_name") or metadata.get("name") if isinstance(metadata, dict) else None
        email = data.get("email")
        return Identity(
            self.issuer,
            subject,
            email if isinstance(email, str) and len(email) <= 254 else None,
            name if isinstance(name, str) and len(name) <= 256 else None,
        )

    def signup(self, body: dict[str, str]) -> SignupResult:
        response = self._request("POST", "signup", json=body)
        if response.status_code in {400, 422}:
            if _object(response).get("error_code") in {"user_already_exists", "email_exists"}:
                return SignupResult(email_confirmation_required=True)
            raise _failure(400, "Could not create the account with that email and password.")
        if not response.is_success:
            raise _unavailable()
        data = _object(response)
        if "access_token" in data or "refresh_token" in data:
            return SignupResult(session=_session(data), email_confirmation_required=False)
        user = data.get("user", data)
        try:
            UUID(user["id"])
        except (KeyError, ValueError, TypeError, AttributeError):
            raise _unavailable() from None
        return SignupResult(email_confirmation_required=True)

    def token(self, grant: Literal["password", "refresh_token"], body: dict[str, str]) -> Session:
        response = self._request("POST", "token", params={"grant_type": grant}, json=body)
        if response.status_code in {400, 401, 403, 422}:
            raise _unauthorized()
        if grant == "refresh_token" and response.status_code == 404:
            if _object(response).get("error_code") in {"refresh_token_not_found", "session_not_found"}:
                raise _unauthorized()
        if not response.is_success:
            raise _unavailable()
        return _session(_object(response))

    def logout(self, bearer: str) -> None:
        response = self._request("POST", "logout", bearer=bearer, params={"scope": "local"})
        if response.status_code in {400, 401, 403}:
            raise _unauthorized()
        if not response.is_success:
            raise _unavailable()


def get_auth() -> SupabaseAuth:
    return SupabaseAuth(
        getenv("SUPABASE_URL", "").strip().rstrip("/"),
        getenv("SUPABASE_PUBLISHABLE_KEY", "").strip(),
    )


def get_bearer_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)],
) -> str:
    if credentials is None or not _valid_token(credentials.credentials):
        raise _unauthorized()
    return credentials.credentials


def get_identity(
    bearer: Annotated[str, Depends(get_bearer_token)], auth: Annotated[SupabaseAuth, Depends(get_auth)],
) -> Identity:
    return auth.identity(bearer)


router = APIRouter(prefix="/api/auth", tags=["auth"], route_class=_AuthRoute)
Auth = Annotated[SupabaseAuth, Depends(get_auth)]
Bearer = Annotated[str, Depends(get_bearer_token)]
VerifiedIdentity = Annotated[Identity, Depends(get_identity)]


@router.post("/signup", response_model=SignupResult, status_code=202)
def signup(body: PasswordCredentials, response: Response, auth: Auth) -> SignupResult:
    data = body.provider_body()
    if len(data["password"]) < 8:
        raise _failure(422, "Use at least eight characters for the password.")
    response.headers.update(_NO_STORE)
    return auth.signup(data)


@router.post("/login", response_model=Session)
def login(body: PasswordCredentials, response: Response, auth: Auth) -> Session:
    response.headers.update(_NO_STORE)
    return auth.token("password", body.provider_body())


@router.post("/refresh", response_model=Session)
def refresh(body: RefreshCredentials, response: Response, auth: Auth) -> Session:
    token = body.refresh_token.get_secret_value()
    if not _valid_token(token):
        raise _unauthorized()
    response.headers.update(_NO_STORE)
    return auth.token("refresh_token", {"refresh_token": token})


@router.post("/logout", status_code=204)
def logout(bearer: Bearer, auth: Auth) -> Response:
    auth.logout(bearer)
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/me")
def me(response: Response, identity: VerifiedIdentity) -> Identity:
    response.headers.update(_NO_STORE)
    return identity
