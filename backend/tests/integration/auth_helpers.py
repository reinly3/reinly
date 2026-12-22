"""Helpers for the Phase 4 integration tests: a fresh tenant with users, and an API client.

Each test gets its own tenant and unique e-mail addresses, so tests don't see each other's
agents or users even though they share one database.
"""

from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml
from fastapi.testclient import TestClient
from httpx import Response
from jsonschema import Draft202012Validator
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.auth.users import UserService
from reinly_server.core.config import Settings, load_settings
from reinly_server.core.db import create_engine, create_session_factory
from reinly_server.main import create_app
from reinly_server.tenancy.service import TenantService

DESIGN_SPEC = Path(__file__).resolve().parents[3] / "docs" / "architecture" / "api" / "openapi.yaml"
T = TypeVar("T")


def settings_for_test(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": "test",
        "login_attempts_per_minute": 1000,
        "rate_limit_per_minute": 100_000,
        # A shared CI runner can stall Redis for more than the production default (200 ms);
        # the rate limiter then fails closed with 503 and an unrelated test fails. No test
        # here measures the timeout itself; Redis outages are tested with dead servers.
        "redis_timeout_ms": 2000,
    }
    values.update(overrides)
    return load_settings(**values)


def run_db(work: Callable[[AsyncSession], Awaitable[T]], settings: Settings | None = None) -> T:
    """Run ``work(session)`` in its own transaction (committed) and return its result."""

    async def inner() -> T:
        engine = create_engine(settings or settings_for_test())
        try:
            async with create_session_factory(engine)() as session, session.begin():
                return await work(session)
        finally:
            await engine.dispose()

    return asyncio.run(inner())


def new_password() -> str:
    return "pw-" + secrets.token_urlsafe(16)


@dataclass
class Person:
    user_id: str
    email: str
    password: str
    role: str


@dataclass
class World:
    tenant_id: str
    users: dict[str, Person] = field(default_factory=dict)

    def name(self, base: str = "agent") -> str:
        return f"{base}-{uuid.uuid4().hex[:10]}"


def make_world(roles: tuple[str, ...] = ("superadmin", "approver", "auditor")) -> World:
    suffix = uuid.uuid4().hex[:12]

    async def work(session: AsyncSession) -> World:
        tenant = await TenantService(session).create(f"test-{suffix}")
        world = World(tenant_id=tenant.id)
        users = UserService(session)
        for role in roles:
            password = new_password()
            email = f"{role}-{suffix}@example.com"
            user = await users.create(
                tenant_id=tenant.id, email=email, display_name=role, role=role, password=password
            )
            world.users[role] = Person(user.id, email, password, role)
        return world

    return run_db(work)


@contextmanager
def api_client(settings: Settings | None = None) -> Iterator[TestClient]:
    app = create_app(settings or settings_for_test(), configure_logs=False)
    with TestClient(app) as client:  # runs the lifespan: real database and Redis
        yield client


def login(client: TestClient, user: Person) -> dict[str, Any]:
    response = client.post(
        "/v1/admin/auth/login", json={"email": user.email, "password": user.password}
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


_spec: dict[str, Any] | None = None


def design_spec() -> dict[str, Any]:
    global _spec
    if _spec is None:
        _spec = yaml.safe_load(DESIGN_SPEC.read_text(encoding="utf-8"))
    return _spec


def assert_matches(schema_name: str, response: Response) -> None:
    """The response body validates against ``components.schemas.<schema_name>``."""
    spec = design_spec()
    validator = Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema_name}", "components": spec["components"]}
    )
    errors = [e.message for e in validator.iter_errors(response.json())]
    assert not errors, f"{response.request.url.path} does not match {schema_name}: {errors}"


def assert_problem(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == code
    assert_matches("Problem", response)
