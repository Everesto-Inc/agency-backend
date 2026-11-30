"""Identity: register, login, refresh (rotating), logout, me, data export & account erasure."""
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, EmailStr, Field, field_validator

from agency_edge_gateway.routes_images import image_store
from agency_edge_gateway.schemas import AccountExport, Me, TokenPair
from agency_platform.agents.sessions import SessionStore
from agency_platform.auth.accounts import AccountRepository, RefreshTokenStore
from agency_platform.auth.deps import CurrentUser, get_account_directory, get_token_service
from agency_platform.auth.passwords import MAX_PASSWORD_BYTES
from agency_platform.auth.profiles import ProfileFields, ProfileIn, ProfileOut, ProfileRepository
from agency_platform.auth.tokens import TokenService
from agency_platform.billing.usage import RateLimiter, UsageMeter
from agency_platform.cache import get_redis
from agency_platform.config.registry import plans
from agency_platform.config.settings import get_settings
from agency_platform.db import get_db
from agency_platform.errors import AccountDisabledError, NotFoundError, UnauthorizedError
from agency_platform.service import client_ip, openapi

router = APIRouter()

_LOGIN_WINDOW_S = 15 * 60


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=10)

    @field_validator("password")
    @classmethod
    def _bcrypt_limit(cls, v: str) -> str:
        if len(v.encode()) > MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
        return v


class RegisterBody(Credentials):
    profile: ProfileIn = Field(description="Who you are — saved with the account in one transaction")


class PasswordChange(BaseModel):
    current_password: str = Field(..., max_length=256)
    new_password: str = Field(..., min_length=10)

    @field_validator("new_password")
    @classmethod
    def _bcrypt_limit(cls, v: str) -> str:
        if len(v.encode()) > MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
        return v


class LoginBody(BaseModel):
    email: EmailStr
    password: str = Field(..., max_length=256)


class RefreshBody(BaseModel):
    refresh_token: str = Field(..., min_length=20, max_length=200)


def accounts() -> AccountRepository:
    return AccountRepository(get_db())


def refresh_store() -> RefreshTokenStore:
    return RefreshTokenStore(get_db(), get_settings().refresh_token_ttl_days)


def profile_repo() -> ProfileRepository:
    return ProfileRepository(get_db())


def limiter() -> RateLimiter:
    return RateLimiter(get_redis())


Tokens = Annotated[TokenService, Depends(get_token_service)]
Accounts = Annotated[AccountRepository, Depends(accounts)]
Refresh = Annotated[RefreshTokenStore, Depends(refresh_store)]
Limiter = Annotated[RateLimiter, Depends(limiter)]
Profiles = Annotated[ProfileRepository, Depends(profile_repo)]


async def _pair(user_id: str, email: str, role: str, plan: str, tokens: TokenService, refresh: RefreshTokenStore) -> TokenPair:
    return TokenPair(
        access_token=tokens.issue_access(user_id, email, role),
        refresh_token=await refresh.issue(user_id),
        expires_in=tokens.access_ttl_seconds,
        plan=plan,
    )


AUTH, ACCOUNT = ["Auth"], ["Account"]


@router.post("/register", response_model=TokenPair, status_code=201, tags=AUTH, summary="Create an account",
             responses=openapi.errors(409, 422, 429))
async def register(body: RegisterBody, request: Request, repo: Accounts, tokens: Tokens, refresh: Refresh, rl: Limiter):
    """New accounts start on the signup plan from config/plans.yaml (usually `none`: an admin activates them).
    The person's profile (name, date of birth, occupation…) is saved in the same transaction. Returns tokens."""
    s = get_settings()
    await rl.hit(f"register:{client_ip(request, s.trusted_proxy_count, s.client_ip_header)}", 5, 3600)
    account = await repo.create(body.email, body.password, plans().signup_plan, profile=body.profile)
    return await _pair(account.id, account.email, account.role, account.effective_plan, tokens, refresh)


@router.post("/login", response_model=TokenPair, tags=AUTH, summary="Log in",
             responses=openapi.errors(401, 403, 422, 429))
async def login(body: LoginBody, request: Request, repo: Accounts, tokens: Tokens, refresh: Refresh, rl: Limiter):
    s = get_settings()
    ip = client_ip(request, s.trusted_proxy_count, s.client_ip_header)
    email_key = f"login:email:{body.email.lower()}"
    await rl.hit(f"login:ip:{ip}", 30, _LOGIN_WINDOW_S)
    await rl.hit(email_key, 10, _LOGIN_WINDOW_S)  # brute-force guard per account
    try:
        account = await repo.authenticate(body.email, body.password)
    except AccountDisabledError:
        await rl.reset(email_key, _LOGIN_WINDOW_S)   # right password: not a brute-force attempt
        raise
    await rl.reset(email_key, _LOGIN_WINDOW_S)
    return await _pair(account.id, account.email, account.role, account.effective_plan, tokens, refresh)


@router.post("/refresh", response_model=TokenPair, tags=AUTH, summary="Get a new token pair",
             responses=openapi.errors(401, 403, 422))
async def refresh_tokens(body: RefreshBody, tokens: Tokens, refresh: Refresh):
    """Refresh tokens are single-use. Re-using an old one revokes the whole session (theft detection).
    A deactivated account gets 403 ACCOUNT_DISABLED (and loses every session)."""
    user_id, new_refresh = await refresh.rotate(body.refresh_token)
    account = await get_account_directory().get(user_id)
    if account is None:
        await refresh.revoke_all(user_id)
        raise UnauthorizedError("Account not found")
    if not account.is_active:  # the app shows "an admin has deactivated this account"
        await refresh.revoke_all(user_id)
        raise AccountDisabledError()
    return TokenPair(
        access_token=tokens.issue_access(account.id, account.email, account.role),
        refresh_token=new_refresh,
        expires_in=tokens.access_ttl_seconds,
        plan=account.effective_plan,
    )


@router.post("/logout", status_code=204, tags=AUTH, summary="Log out (revoke the session)",
             responses=openapi.errors(422))
async def logout(body: RefreshBody, refresh: Refresh) -> None:
    await refresh.revoke(body.refresh_token)


@router.get("/me", tags=ACCOUNT, summary="My account, plan and questions left today", responses=openapi.AUTHED)
async def me(user: CurrentUser, profiles: Profiles) -> Me:
    """One read of the profile per page load (not cached: personal data stays out of Redis)."""
    plan = user.plan_config
    return Me(
        profile=await profiles.get(user.id),
        daily_question_limit=user.question_limit,
        questions_today=await UsageMeter(get_redis()).questions_today(user.id),
        id=user.id,
        email=user.email,
        role=user.role,
        plan=user.plan,
        plan_display_name=plan.display_name,
        entitled_topics=plan.topics,
        max_model_tier=plan.max_tier,
    )


@router.post("/me/profile", status_code=201, tags=ACCOUNT, summary="Add my profile (accounts from before sign-up asked for one)",
             responses={**openapi.AUTHED, **openapi.errors(422)})
async def create_profile(body: ProfileIn, user: CurrentUser, profiles: Profiles) -> ProfileOut:
    """Once per account, with the terms accepted. Sending it again changes nothing (use PUT to edit)."""
    return await profiles.create(user.id, body)


@router.put("/me/profile", tags=ACCOUNT, summary="Edit my profile",
            responses={**openapi.AUTHED, **openapi.errors(404, 422)})
async def update_profile(body: ProfileFields, user: CurrentUser, profiles: Profiles) -> ProfileOut:
    out = await profiles.update(user.id, body)
    if out is None:
        raise NotFoundError("No profile yet: create it first (POST /auth/me/profile)")
    return out


@router.put("/me/password", status_code=204, tags=ACCOUNT, summary="Change my password (logs out every session)",
            responses={**openapi.AUTHED, **openapi.errors(422, 429)})
async def change_password(body: PasswordChange, user: CurrentUser, repo: Accounts, refresh: Refresh, rl: Limiter) -> None:
    """Needs the current password. Every refresh token is revoked: other devices must log in again."""
    await rl.hit(f"password:{user.id}", 5, 3600)
    await repo.authenticate(user.email, body.current_password)  # re-auth
    await repo.set_password(user.id, body.new_password)
    await refresh.revoke_all(user.id)


class EraseBody(BaseModel):
    password: str = Field(..., max_length=256, description="Re-authentication for a destructive action")
    confirm: bool = Field(..., description="Must be true")


@router.get("/me/export", tags=ACCOUNT, summary="Download all my data (account, runs, usage)",
            responses=openapi.AUTHED)
async def export_me(user: CurrentUser, repo: Accounts, rl: Limiter) -> AccountExport:
    await rl.hit(f"export:{user.id}", 5, 3600)
    return await repo.export(user.id)


@router.delete("/me", status_code=204, tags=ACCOUNT, summary="Permanently delete my account and personal data",
               responses={**openapi.AUTHED, **openapi.errors(422)})
async def erase_me(body: EraseBody, user: CurrentUser, repo: Accounts, refresh: Refresh, request: Request) -> None:
    if not body.confirm:
        raise UnauthorizedError("Confirmation required")
    await repo.authenticate(user.email, body.password)  # re-auth before a destructive action
    await refresh.revoke_all(user.id)
    await repo.erase(user.id)
    await SessionStore(get_redis()).forget_user(user.id)
    await image_store(request).delete_user(user.id)   # pictures the user sent (bucket + rows)
    await get_account_directory().invalidate(user.id)
