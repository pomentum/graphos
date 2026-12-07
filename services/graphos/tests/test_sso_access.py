"""Access from configuration, and what goes with it (ADR-0021)."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from graphos import identity
from graphos.app import configured_grants

from .fake_idp import AUDIENCE, FakeIdp
from .test_auth_routes_more import _app, _http


def test_every_level_can_be_given_to_a_provider_group_or_role() -> None:
    parsed = identity.parse_configured_grants(
        "group:ops=admin; group:analysts=read@sales_*;role:builder=create_tenants@team_*;"
        " sub:u-1=owner@acme; client:loader=write@acme ;",
    )
    assert parsed == [
        ("oidc-group:ops", "*", "admin"), ("oidc-group:analysts", "sales_*", "read"),
        ("oidc-role:builder", "team_*", "create_tenants"), ("oidc-sub:u-1", "acme", "owner"),
        ("oidc-client:loader", "acme", "write"),
    ]


@pytest.mark.parametrize("entry", ["ops=admin", "user:bob=admin", "group:ops", "group:=read"])
def test_a_wrong_entry_is_refused(entry: str) -> None:
    with pytest.raises(ValueError, match="GRAPHOS_OIDC_GRANTS"):
        identity.parse_configured_grants(entry)


async def test_configured_access_applies_without_a_stored_grant() -> None:
    idp = FakeIdp()
    app, _ = await _app(idp=idp)
    store = app.state.access_store
    store.configured = configured_grants(
        store, "group:analysts=read@sales_*; group:analysts=create_tenants@team_*")
    token = idp.access_token(sub="u-9", preferred_username="ann", groups=["analysts"])
    async with _http(app) as http:
        me = (await http.get("/v1/me", headers={"Authorization": f"Bearer {token}"})).json()
    assert (me["admin"], me["create_tenants"]) == (False, ["team_*"])
    principal = store.principal_for(app.state.oidc.identity(
        {"sub": "u-9", "groups": ["analysts"], "aud": AUDIENCE}))
    assert principal.level("sales_eu") is not None and principal.level("hr") is None


async def test_an_admin_on_a_single_tenant_is_refused_at_start() -> None:
    app, _ = await _app(idp=FakeIdp())
    with pytest.raises(RuntimeError, match="GRAPHOS_OIDC_GRANTS"):
        configured_grants(app.state.access_store, "group:ops=admin@acme")


async def test_the_default_password_is_refused_once_configuration_names_an_admin() -> None:
    app, _ = await _app(idp=FakeIdp())
    store = app.state.access_store
    store.configured = configured_grants(store, "group:ops=admin")
    async with _http(app) as http:
        resp = await http.post("/v1/auth/login",
                               json={"user": "graphos", "password": "graphos"})
    assert resp.status_code == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize("level", ["read", "write", "maintain", "owner"])
@pytest.mark.parametrize("subject", ["group:team", "role:team", "sub:u-5"])
async def test_each_level_reaches_a_person_by_group_role_or_name(level: str, subject: str) -> None:
    app, _ = await _app(idp=FakeIdp())
    store = app.state.access_store
    store.configured = configured_grants(store, f"{subject}={level}@acme")
    who = app.state.oidc.identity({"sub": "u-5", "groups": ["team"], "roles": ["team"]})
    principal = store.principal_for(who)
    assert principal.admin is False and not principal.create_tenants
    assert principal.level("acme").label == level and principal.level("other") is None
