"""Account repository: password change + account listing (fake DB, real bcrypt)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
os.environ.setdefault("CONFIG_DIR", str(ROOT / "config"))

from agency_platform.auth.accounts import AccountRepository
from agency_platform.auth.passwords import verify_password

UID = "6f1c2c1e-3b9d-4a51-9a52-0b5a4c1d2e3f"


class FakeDb:
    def __init__(self, matched: int = 1) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.matched = matched

    async def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self.matched

    async def fetch(self, sql, params=None):
        self.calls.append((sql, params))
        return [{"id": UID, "email": "a@b.c", "role": "user", "plan": "none"}]


async def test_set_password_stores_a_hash_not_the_password():
    db = FakeDb()
    assert await AccountRepository(db).set_password(UID, "new-secret-password") is True
    sql, (hashed, uid) = db.calls[0]
    assert sql.startswith("UPDATE users SET hashed_password") and uid == UID
    assert hashed != "new-secret-password" and await verify_password("new-secret-password", hashed)


async def test_set_password_unknown_user():
    assert await AccountRepository(FakeDb(matched=0)).set_password(UID, "new-secret-password") is False


async def test_list_accounts_filters_by_plan():
    db = FakeDb()
    repo = AccountRepository(db)
    assert (await repo.list_accounts("none", 10))[0]["plan"] == "none"
    assert "WHERE u.plan = %s" in db.calls[0][0] and "LEFT JOIN user_profiles" in db.calls[0][0] and db.calls[0][1] == ("none", 10)
    await repo.list_accounts()
    assert "WHERE" not in db.calls[1][0] and db.calls[1][1] == (100,)


async def test_a_stored_value_that_is_not_a_hash_never_logs_in_and_never_crashes():
    from agency_platform.auth.passwords import verify_password
    assert await verify_password("anything", "!") is False
    assert await verify_password("anything", None) is False


class RowDb(FakeDb):
    def __init__(self, row) -> None:
        super().__init__()
        self.row = row

    async def fetchrow(self, sql, params=None):
        return self.row


async def test_deactivated_account_is_told_so_only_with_the_right_password():
    import pytest

    from agency_platform.auth.passwords import hash_password
    from agency_platform.errors import AccountDisabledError, UnauthorizedError
    row = {"id": UID, "email": "a@b.c", "role": "user", "plan": "free", "plan_expires_at": None, "is_active": 0,
           "daily_question_limit": None, "hashed_password": await hash_password("right-password")}
    repo = AccountRepository(RowDb(row))
    with pytest.raises(UnauthorizedError):          # wrong password: the generic answer, nothing revealed
        await repo.authenticate("a@b.c", "wrong-password")
    with pytest.raises(AccountDisabledError):        # right password: "an admin has deactivated this account"
        await repo.authenticate("a@b.c", "right-password")
    row["is_active"], row["daily_question_limit"] = 1, 7
    account = await repo.authenticate("a@b.c", "right-password")
    assert account.is_active and account.daily_question_limit == 7


async def test_set_active_and_question_limit_report_unknown_users():
    db = FakeDb()
    repo = AccountRepository(db)
    assert await repo.set_active(UID, False) is True and db.calls[0][1] == (False, UID)
    assert await repo.set_question_limit(UID, None) is True and db.calls[1][1] == (None, UID)
    assert await AccountRepository(FakeDb(matched=0)).set_question_limit(UID, 5) is False
