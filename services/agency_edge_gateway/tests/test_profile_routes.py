"""Sign-up with a profile, /me with the profile, add / edit it — handlers called with fakes, no DB."""
from datetime import UTC, date, datetime
from types import SimpleNamespace

import fakeredis.aioredis
import pytest

from agency_edge_gateway import routes_auth
from agency_platform.auth.profiles import ProfileFields, ProfileIn, to_out
from agency_platform.errors import NotFoundError

BORN = date(1996, 4, 12)
FIELDS = {"first_name": "Jacer", "last_name": "Khadka", "date_of_birth": BORN, "occupation": "student"}
ROW = FIELDS | {"occupation_other": None, "organization": None, "country": None, "use_cases": None, "referral": None,
                "terms_accepted_at": datetime(2026, 11, 30, tzinfo=UTC)}


class Accounts:
    async def create(self, email, password, plan, role="user", profile=None):
        self.args = (email, plan, profile)
        return SimpleNamespace(id="u1", email=email, role="user", effective_plan=plan)


class Profiles:
    def __init__(self, row=None):
        self.row = row

    async def get(self, user_id):
        return to_out(self.row) if self.row else None

    async def create(self, user_id, p):
        self.row = ROW | p.model_dump(exclude={"accept_terms"})
        return to_out(self.row)

    async def update(self, user_id, p):
        if not self.row:
            return None
        self.row |= p.model_dump()
        return to_out(self.row)


class Tokens:
    access_ttl_seconds = 900

    def issue_access(self, *_a):
        return "access"


class Refresh:
    async def issue(self, user_id):
        return "refresh-token"


class Limiter:
    async def hit(self, *_a):
        return None


REQUEST = SimpleNamespace(headers={}, client=SimpleNamespace(host="1.2.3.4"))
USER = SimpleNamespace(id="u1", email="j@x.io", role="user", plan="none", question_limit=20,
                       plan_config=SimpleNamespace(display_name="No subscription", topics=[], max_tier="low"))


async def test_sign_up_hands_the_profile_to_the_account_transaction():
    repo = Accounts()
    body = routes_auth.RegisterBody(email="j@x.io", password="a-good-password",
                                    profile=ProfileIn(**FIELDS, accept_terms=True))
    pair = await routes_auth.register(body, REQUEST, repo, Tokens(), Refresh(), Limiter())
    assert pair.access_token == "access" and repo.args[2].first_name == "Jacer"


def test_sign_up_without_a_profile_is_refused():
    with pytest.raises(ValueError):
        routes_auth.RegisterBody(email="j@x.io", password="a-good-password")


async def test_me_carries_the_profile(monkeypatch):
    monkeypatch.setattr(routes_auth, "get_redis", lambda: fakeredis.aioredis.FakeRedis(decode_responses=True))
    me = await routes_auth.me(USER, Profiles(ROW))
    assert me.profile.first_name == "Jacer" and me.profile.occupation_label == "Student"
    assert (await routes_auth.me(USER, Profiles())).profile is None          # older account: the app asks once


async def test_add_then_edit_my_profile():
    profiles = Profiles()
    with pytest.raises(NotFoundError):
        await routes_auth.update_profile(ProfileFields(**FIELDS), USER, profiles)
    out = await routes_auth.create_profile(ProfileIn(**FIELDS, accept_terms=True), USER, profiles)
    assert out.first_name == "Jacer"
    out = await routes_auth.update_profile(ProfileFields(**FIELDS | {"first_name": "Jac"}), USER, profiles)
    assert out.first_name == "Jac"
