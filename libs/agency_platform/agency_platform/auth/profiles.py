"""Who the person behind an account is: name, date of birth, occupation, optional details (sign-up form).

Kept apart from `users` on purpose (migration 0020): `users` is read on every request and cached in Redis for auth
and quotas; personal data has no business in that hot path or in the cache. The web app reads the profile once per
page load through GET /auth/me ("Good evening, Jacer"); nothing here is sent to an LLM or put in a token.

Rules are validated here, once, and mirrored in the web app (src/lib/profile.ts) only for instant feedback.
"""
import re
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from agency_platform.db import Database

MIN_AGE = 16      # GDPR art. 8: the age of digital consent we design for (strictest EU default)
MAX_AGE = 120

Occupation = Literal["student", "software_it", "engineering", "business_finance", "healthcare", "education", "other"]
UseCase = Literal["ev", "shopping", "finance", "other"]
Referral = Literal["friend", "search", "social", "work_school", "event", "other"]

OCCUPATION_LABELS: dict[str, str] = {
    "student": "Student",
    "software_it": "Software & IT",
    "engineering": "Engineering",
    "business_finance": "Business & finance",
    "healthcare": "Healthcare",
    "education": "Education",
    "other": "Other",
}

# Letters of any script, joined by single spaces, hyphens, apostrophes or dots: "Anne-Marie", "O'Neil", "José Luis",
# "Nguyễn", "J.". No digits, no symbols, no URLs (names end up on screen and in exports).
_NAME = re.compile(r"[^\W\d_]+(?:[ '’.\-][^\W\d_]+)*\.?")
_COUNTRY = re.compile(r"[A-Z]{2}")


def _clean_name(v: str) -> str:
    v = " ".join(v.split())                     # trim + collapse inner whitespace
    if not _NAME.fullmatch(v):
        raise ValueError("use letters only (spaces, hyphens and apostrophes are fine)")
    return v


def _clean_optional(v: str | None) -> str | None:
    if v is None:
        return None
    v = " ".join(v.split())
    return v or None


def _clean_country(v: str | None) -> str | None:
    if v is None or not v.strip():
        return None
    v = v.strip().upper()
    if not _COUNTRY.fullmatch(v):
        raise ValueError("use a two-letter country code, e.g. FR")
    return v


def age_on(born: date, today: date) -> int:
    """Whole years between born and today (a 29 February birthday counts from 1 March in other years)."""
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _check_birth(v: date) -> date:
    today = datetime.now(UTC).date()
    if v > today:
        raise ValueError("can't be in the future")
    age = age_on(v, today)
    if age < MIN_AGE:
        raise ValueError(f"you must be at least {MIN_AGE} to create an account")
    if age > MAX_AGE:
        raise ValueError("please check the year")
    return v


Name = Annotated[str, Field(min_length=1, max_length=60), AfterValidator(_clean_name)]
Optional80 = Annotated[str | None, Field(default=None, max_length=80), AfterValidator(_clean_optional)]
Optional120 = Annotated[str | None, Field(default=None, max_length=120), AfterValidator(_clean_optional)]


class ProfileFields(BaseModel):
    """Everything the person can edit later (Account → Profile)."""
    model_config = ConfigDict(extra="forbid")

    first_name: Name = Field(description="Shown in the greeting: “Good evening, <first name>”", examples=["Jacer"])
    last_name: Name = Field(examples=["Khadka"])
    date_of_birth: Annotated[date, AfterValidator(_check_birth)] = Field(
        description=f"At least {MIN_AGE} years old", examples=["1996-04-12"])
    occupation: Occupation
    occupation_other: Optional80 = Field(default=None, description="Required when occupation = other")
    organization: Optional120 = Field(default=None, description="Company or school (optional)")
    country: Annotated[str | None, AfterValidator(_clean_country)] = Field(
        default=None, description="ISO 3166-1 alpha-2, e.g. FR (optional)")
    use_cases: list[UseCase] = Field(default_factory=list, max_length=4,
                                     description="What they want help with (optional)")
    referral: Referral | None = Field(default=None, description="How they heard of us (optional)")

    @model_validator(mode="after")
    def _consistent(self) -> "ProfileFields":
        if self.occupation == "other" and not self.occupation_other:
            raise ValueError("occupation_other: tell us your occupation")
        if self.occupation != "other":
            self.occupation_other = None                 # never keep a stale free text
        self.use_cases = list(dict.fromkeys(self.use_cases))   # de-duplicate, keep order
        return self


class ProfileIn(ProfileFields):
    """Sign-up / first completion: the terms must be accepted once."""
    accept_terms: Literal[True] = Field(description="Must be true: terms of use and privacy notice accepted")


class ProfileOut(BaseModel):
    first_name: str
    last_name: str
    date_of_birth: date
    occupation: Occupation
    occupation_label: str
    occupation_other: str | None = None
    organization: str | None = None
    country: str | None = None
    use_cases: list[str]
    referral: str | None = None
    terms_accepted_at: datetime


_COLS = ("first_name, last_name, date_of_birth, occupation, occupation_other, organization, country, use_cases, "
         "referral, terms_accepted_at")


def to_out(row: dict[str, Any]) -> ProfileOut:
    return ProfileOut(**{k: row[k] for k in _COLS.split(", ")} | {
        "use_cases": row["use_cases"] or [],
        "occupation_label": OCCUPATION_LABELS.get(row["occupation"], row["occupation"]),
    })


def _values(p: ProfileFields) -> tuple:
    return (p.first_name, p.last_name, p.date_of_birth, p.occupation, p.occupation_other, p.organization, p.country,
            p.use_cases or None, p.referral)


INSERT_SQL = (
    "INSERT INTO user_profiles (user_id, first_name, last_name, date_of_birth, occupation, occupation_other, "
    "organization, country, use_cases, referral, terms_accepted_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(6))"
)


CREATE_ONCE_SQL = (
    "INSERT INTO user_profiles (user_id, first_name, last_name, date_of_birth, occupation, occupation_other, "
    "organization, country, use_cases, referral, terms_accepted_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP(6)) "
    "ON DUPLICATE KEY UPDATE user_id = user_id"
)


class ProfileRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, user_id: str) -> ProfileOut | None:
        row = await self._db.fetchrow(f"SELECT {_COLS} FROM user_profiles WHERE user_id = %s", (user_id,))
        return to_out(row) if row else None

    async def create(self, user_id: str, p: ProfileIn) -> ProfileOut:
        """First profile of an existing account (accounts from before sign-up asked for one). Terms accepted now."""
        await self._db.execute(CREATE_ONCE_SQL, (user_id, *_values(p)))   # a double submit is a no-op
        return await self.get(user_id)  # type: ignore[return-value]

    async def update(self, user_id: str, p: ProfileFields) -> ProfileOut | None:
        """Edit (Account → Profile). None = no profile yet (create it first, with the terms)."""
        matched = await self._db.execute(
            "UPDATE user_profiles SET first_name = %s, last_name = %s, date_of_birth = %s, occupation = %s, "
            "occupation_other = %s, organization = %s, country = %s, use_cases = %s, referral = %s "
            "WHERE user_id = %s",
            (*_values(p), user_id),
        )
        return await self.get(user_id) if matched else None


def insert_params(user_id: str, p: ProfileIn) -> tuple:
    """For AccountRepository.create: the profile row in the same transaction as the account."""
    return (user_id, *_values(p))
