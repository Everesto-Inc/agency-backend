"""Sign-up profile: validation rules, age, and the account + profile transaction (fake DB)."""
import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pymysql
import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))

from agency_platform.auth.accounts import AccountRepository
from agency_platform.auth.profiles import MIN_AGE, ProfileFields, ProfileIn, ProfileRepository, age_on, to_out
from agency_platform.errors import ConflictError

TODAY = datetime.now(UTC).date()


def years_ago(n: int, days: int = 0) -> date:
    d = TODAY.replace(year=TODAY.year - n) if not (TODAY.month == 2 and TODAY.day == 29) else date(TODAY.year - n, 2, 28)
    return date.fromordinal(d.toordinal() + days)


def profile(**over) -> dict:
    base = {"first_name": "Jacer", "last_name": "Khadka", "date_of_birth": years_ago(30).isoformat(),
            "occupation": "software_it", "accept_terms": True}
    return base | over


def test_a_complete_profile_is_cleaned():
    p = ProfileIn(**profile(first_name="  Anne-Marie  ", last_name="O'Neil", country="fr",
                            organization="  Everesto   Inc ", use_cases=["ev", "ev", "finance"]))
    assert (p.first_name, p.last_name, p.country, p.organization) == ("Anne-Marie", "O'Neil", "FR", "Everesto Inc")
    assert p.use_cases == ["ev", "finance"]                       # de-duplicated, order kept


@pytest.mark.parametrize("name", ["José Luis", "Nguyễn", "Zoë", "J.", "Mary Jane", "D'Angelo", "Ólafur"])
def test_names_of_any_script_are_accepted(name):
    assert ProfileIn(**profile(first_name=name)).first_name == name


@pytest.mark.parametrize("name", ["", "   ", "R2D2", "http://x.io", "a  -b", "<script>", "Jo--hn", "x" * 61])
def test_names_reject_digits_symbols_and_junk(name):
    with pytest.raises(ValidationError):
        ProfileIn(**profile(first_name=name))


def test_age_rules():
    assert age_on(date(2000, 6, 15), date(2016, 6, 14)) == 15
    assert age_on(date(2000, 6, 15), date(2016, 6, 15)) == 16
    assert age_on(date(2004, 2, 29), date(2021, 2, 28)) == 16     # leap-day birthday: 17 only from 1 March
    assert ProfileIn(**profile(date_of_birth=years_ago(MIN_AGE).isoformat()))   # exactly 16 today: welcome
    for bad in (years_ago(MIN_AGE, days=1), date.fromordinal(TODAY.toordinal() + 1), years_ago(121)):
        with pytest.raises(ValidationError):
            ProfileIn(**profile(date_of_birth=bad.isoformat()))


def test_other_occupation_needs_words_and_free_text_never_goes_stale():
    with pytest.raises(ValidationError, match="occupation_other"):
        ProfileIn(**profile(occupation="other"))
    assert ProfileIn(**profile(occupation="other", occupation_other="Pilot")).occupation_other == "Pilot"
    assert ProfileIn(**profile(occupation="student", occupation_other="Pilot")).occupation_other is None


def test_terms_must_be_accepted_and_unknown_fields_are_refused():
    for bad in ({"accept_terms": False}, {"accept_terms": None}, {"occupation": "astronaut"},
                {"country": "France"}, {"use_cases": ["crypto"]}, {"is_admin": True}):
        with pytest.raises(ValidationError):
            ProfileIn(**profile(**bad))
    edit = {k: v for k, v in profile().items() if k != "accept_terms"}
    assert ProfileFields(**edit).first_name == "Jacer"              # editing doesn't ask for the terms again


# ------------------------------------------------------------------ repository (fake DB)
class Conn:
    def __init__(self, db) -> None:
        self.db = db

    async def execute(self, sql, params=None):
        if sql.startswith("INSERT INTO users") and self.db.duplicate:
            raise pymysql.err.IntegrityError(1062, "Duplicate entry")
        self.db.pending.append((sql, params))
        return 1


class FakeDb:
    def __init__(self, duplicate=False) -> None:
        self.duplicate, self.pending, self.committed = duplicate, [], []

    @asynccontextmanager
    async def transaction(self):
        self.pending = []
        yield Conn(self)                 # an exception skips the commit below = rollback
        self.committed += self.pending


async def test_sign_up_writes_account_and_profile_in_one_transaction():
    db = FakeDb()
    account = await AccountRepository(db).create("New@X.io", "a-good-password", "none", profile=ProfileIn(**profile()))
    assert account.email == "new@x.io" and account.plan == "none"
    (users_sql, users_args), (prof_sql, prof_args) = db.committed
    assert users_sql.startswith("INSERT INTO users") and prof_sql.startswith("INSERT INTO user_profiles")
    assert prof_args[0] == users_args[0] == account.id and prof_args[1:3] == ("Jacer", "Khadka")


async def test_a_duplicate_email_leaves_nothing_behind():
    db = FakeDb(duplicate=True)
    with pytest.raises(ConflictError):
        await AccountRepository(db).create("a@x.io", "a-good-password", "none", profile=ProfileIn(**profile()))
    assert db.committed == []


async def test_profile_repository_reads_and_labels():
    row = {"first_name": "Jacer", "last_name": "Khadka", "date_of_birth": date(1996, 4, 12), "occupation": "student",
           "occupation_other": None, "organization": None, "country": "FR", "use_cases": None, "referral": None,
           "terms_accepted_at": datetime(2026, 11, 30, 12, 0)}
    out = to_out(row)
    assert out.occupation_label == "Student" and out.use_cases == []

    class Db:
        async def fetchrow(self, sql, params=None):
            return None

        async def execute(self, sql, params=None):
            return 0
    assert await ProfileRepository(Db()).get("u") is None
    assert await ProfileRepository(Db()).update("u", ProfileFields(**{k: v for k, v in profile().items()
                                                                       if k != "accept_terms"})) is None
