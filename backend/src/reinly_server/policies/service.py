"""Policies, roles and policy set versions (6.1.x, 6.2.x, 6.3.4-6.3.6).

* Every change to a Policy or Role document creates a new **document version** and a new
  immutable **policy set version** (the list of document versions in force). The tenant
  points at its current set. Decisions will record the set they used (NFR-12).
* A change is linted against the whole resulting set first; errors refuse the change.
* Every change is audited (who, what, versions) and announced as ``policy.changed``.
* Compiled sets are cached by set version, so a change is picked up on the next
  evaluation by every API replica (the current version is read per evaluation).
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from reinly_server.agents.models import Agent
from reinly_server.audit.service import AuditService
from reinly_server.auth.principals import AdminPrincipal
from reinly_server.core.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    ReinlyError,
    ValidationFailedError,
)
from reinly_server.core.ids import new_id
from reinly_server.core.repository import Service
from reinly_server.events.service import EventService
from reinly_server.policies.documents import (
    DocumentError,
    ParsedDocument,
    default_pack,
    dump_documents,
    parse_documents,
)
from reinly_server.policies.engine import (
    ActionInput,
    AgentContext,
    CompiledPolicySet,
    PolicyResult,
)
from reinly_server.policies.lint import LintWarning, lint
from reinly_server.policies.matching import glob
from reinly_server.policies.models import (
    AgentRole,
    PolicyDocument,
    PolicyDocumentVersion,
    PolicySetVersion,
    ResourceLabel,
    Target,
)
from reinly_server.tenancy.models import Tenant

Change = Literal["created", "updated", "deleted", "rolled_back"]
CACHE_SIZE = 64
_compiled_cache: OrderedDict[str, CompiledPolicySet] = OrderedDict()


class PolicyInvalidError(ReinlyError):
    code = ErrorCode.POLICY_INVALID


def _now() -> datetime:
    return datetime.now(UTC)


def _invalid(errors: Sequence[DocumentError]) -> PolicyInvalidError:
    return PolicyInvalidError(
        "; ".join(f"{e.document}: {e.message}" for e in errors[:5]),
        errors=[
            {"pointer": e.pointer or "/source_yaml", "message": f"{e.document}: {e.message}"}
            for e in errors[:20]
        ],
    )


@dataclass(frozen=True)
class DocumentView:
    document: PolicyDocument
    version: PolicyDocumentVersion
    policy_set_version: int | None


@dataclass(frozen=True)
class ValidationOutcome:
    errors: list[DocumentError]
    warnings: list[LintWarning]

    @property
    def valid(self) -> bool:
        return not self.errors


class PolicyService(Service):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)
        self.audit = AuditService(session)
        self.events = EventService(session)
        self._sets: dict[tuple[str, int], PolicySetVersion] = {}
        self._labels: dict[str, Any] = {}

    # ================================================================ reading

    async def current_set(self, tenant_id: str) -> PolicySetVersion | None:
        psv_id = await self.session.scalar(
            select(Tenant.current_policy_set_version_id).where(Tenant.id == tenant_id)
        )
        psv = await self.session.get(PolicySetVersion, psv_id) if psv_id else None
        if psv is not None:
            self._sets[(tenant_id, psv.version)] = psv
        return psv

    async def set_by_number(self, tenant_id: str, version: int) -> PolicySetVersion:
        known = self._sets.get((tenant_id, version))  # versions are immutable (18.8)
        if known is not None:
            return known
        psv = await self.session.scalar(
            select(PolicySetVersion).where(
                PolicySetVersion.tenant_id == tenant_id, PolicySetVersion.version == version
            )
        )
        if psv is None:
            raise NotFoundError(f"policy set version {version} not found")
        return psv

    async def members(
        self, psv: PolicySetVersion | None
    ) -> list[tuple[PolicyDocument, PolicyDocumentVersion]]:
        if psv is None or not psv.document_version_ids:
            return []
        rows = await self.session.execute(
            select(PolicyDocument, PolicyDocumentVersion)
            .join(PolicyDocumentVersion, PolicyDocumentVersion.document_id == PolicyDocument.id)
            .where(PolicyDocumentVersion.id.in_(psv.document_version_ids))
            .order_by(PolicyDocument.kind.desc(), PolicyDocument.name)
        )
        return [(d, v) for d, v in rows.all()]

    async def compiled(self, tenant_id: str) -> CompiledPolicySet:
        """The tenant's current set, compiled (cached per set version)."""
        psv = await self.current_set(tenant_id)
        if psv is None:
            return CompiledPolicySet([], version=None)  # no policies and no roles: deny all
        cached = _compiled_cache.get(psv.id)
        if cached is not None:
            _compiled_cache.move_to_end(psv.id)
            return cached
        members = await self.members(psv)
        compiled = CompiledPolicySet(
            [(v.content, v.version) for _, v in members], version=psv.version
        )
        _compiled_cache[psv.id] = compiled
        while len(_compiled_cache) > CACHE_SIZE:
            _compiled_cache.popitem(last=False)
        return compiled

    async def list_documents(self, tenant_id: str, kind: str | None) -> list[DocumentView]:
        psv = await self.current_set(tenant_id)
        return [
            DocumentView(d, v, psv.version if psv else None)
            for d, v in await self.members(psv)
            if kind is None or d.kind == kind
        ]

    async def get_document(self, tenant_id: str, policy_id: str) -> DocumentView:
        document = await self._document(tenant_id, policy_id)
        psv = await self.current_set(tenant_id)
        version = await self._latest_version(document.id)
        return DocumentView(document, version, psv.version if psv else None)

    async def versions(self, tenant_id: str, policy_id: str) -> Sequence[PolicyDocumentVersion]:
        document = await self._document(tenant_id, policy_id, include_deleted=True)
        result = await self.session.scalars(
            select(PolicyDocumentVersion)
            .where(PolicyDocumentVersion.document_id == document.id)
            .order_by(PolicyDocumentVersion.version.desc())
        )
        return result.all()

    async def export(self, tenant_id: str, version: int | None = None) -> str:
        psv = await (
            self.set_by_number(tenant_id, version) if version else self.current_set(tenant_id)
        )
        return dump_documents([v.content for _, v in await self.members(psv)])

    # ================================================================ validation

    async def validate(self, tenant_id: str, source_yaml: str) -> ValidationOutcome:
        """Schema + lint of documents as they would be after applying them (nothing saved)."""
        parsed = parse_documents(source_yaml)
        if not parsed.ok:
            return ValidationOutcome(parsed.errors, [])
        current = {
            (d.kind, d.name): v.content
            for d, v in await self.members(await self.current_set(tenant_id))
        }
        for doc in parsed.documents:
            current[(doc.kind, doc.name)] = doc.content
        errors, warnings = lint(current.values(), known_agent_ids=await self._agent_ids(tenant_id))
        mine = {d.name for d in parsed.documents}
        return ValidationOutcome(errors, [w for w in warnings if w.document in mine])

    async def _agent_ids(self, tenant_id: str) -> set[str]:
        return set(
            (await self.session.scalars(select(Agent.id).where(Agent.tenant_id == tenant_id))).all()
        )

    # ================================================================ writing

    async def create(
        self, actor: AdminPrincipal, source_yaml: str, change_note: str | None
    ) -> DocumentView:
        doc = self._single(source_yaml)
        existing = await self._by_name(actor.tenant_id, doc.kind, doc.name)
        if existing is not None and existing.deleted_at is None:
            raise ConflictError(f"{doc.kind} {doc.name!r} already exists")
        await self._apply(actor.tenant_id, actor.user_id, [(doc, "created")], change_note)
        created = await self._by_name(actor.tenant_id, doc.kind, doc.name)
        if created is None:  # pragma: no cover - written just above
            raise NotFoundError("document not found after create")
        return await self.get_document(actor.tenant_id, created.id)

    async def update(
        self,
        actor: AdminPrincipal,
        policy_id: str,
        if_match: str,
        source_yaml: str,
        change_note: str | None,
    ) -> DocumentView:
        document = await self._document(actor.tenant_id, policy_id, lock=True)
        latest = await self._latest_version(document.id)
        if if_match.strip('"') != str(latest.version):
            raise ConflictError(f"document is at version {latest.version}, not {if_match}")
        doc = self._single(source_yaml)
        if (doc.kind, doc.name) != (document.kind, document.name):
            raise ValidationFailedError(
                "kind and metadata.name can't change; create a new document"
            )
        await self._apply(actor.tenant_id, actor.user_id, [(doc, "updated")], change_note)
        return await self.get_document(actor.tenant_id, policy_id)

    async def rollback(
        self, actor: AdminPrincipal, policy_id: str, to_version: int, change_note: str
    ) -> DocumentView:
        document = await self._document(actor.tenant_id, policy_id, lock=True, include_deleted=True)
        old = await self.session.scalar(
            select(PolicyDocumentVersion).where(
                PolicyDocumentVersion.document_id == document.id,
                PolicyDocumentVersion.version == to_version,
            )
        )
        if old is None:
            raise NotFoundError(f"version {to_version} not found")
        restored = ParsedDocument(old.content, old.source_yaml or dump_documents([old.content]))
        await self._apply(actor.tenant_id, actor.user_id, [(restored, "rolled_back")], change_note)
        return await self.get_document(actor.tenant_id, policy_id)

    async def delete_document(self, actor: AdminPrincipal, policy_id: str) -> None:
        document = await self._document(actor.tenant_id, policy_id, lock=True)
        if document.kind == "Role":
            assigned = await self.session.scalar(
                select(AgentRole.agent_id).where(AgentRole.role_document_id == document.id).limit(1)
            )
            if assigned is not None:
                raise ConflictError("role is assigned to agents; remove it from them first")
        await self._apply(actor.tenant_id, actor.user_id, [], None, deletions=[document])

    async def import_documents(
        self,
        actor: AdminPrincipal,
        source_yaml: str,
        mode: Literal["merge", "replace"],
        change_note: str | None,
    ) -> ValidationOutcome:
        parsed = parse_documents(source_yaml)
        if not parsed.ok:
            raise _invalid(parsed.errors)
        current = await self.members(await self.current_set(actor.tenant_id))
        changes: list[tuple[ParsedDocument, Change]] = []
        names = {(d.kind, d.name) for d in parsed.documents}
        existing = {(d.kind, d.name): (d, v) for d, v in current}
        for doc in parsed.documents:
            changes.append((doc, "updated" if (doc.kind, doc.name) in existing else "created"))
        deletions = (
            [d for key, (d, _) in existing.items() if key not in names] if mode == "replace" else []
        )
        for d in deletions:
            if d.kind == "Role" and await self.session.scalar(
                select(AgentRole.agent_id).where(AgentRole.role_document_id == d.id).limit(1)
            ):
                raise ConflictError(f"role {d.name!r} is assigned to agents and can't be removed")
        warnings = await self._apply(
            actor.tenant_id, actor.user_id, changes, change_note, deletions=deletions
        )
        return ValidationOutcome([], warnings)

    async def install_default_pack(self, tenant_id: str) -> bool:
        """Install the default pack on a tenant that has no policy set yet (6.2.9)."""
        if await self.current_set(tenant_id) is not None:
            return False
        docs = [ParsedDocument(c, dump_documents([c])) for c in default_pack()]
        await self._apply(tenant_id, None, [(d, "created") for d in docs], "default policy pack")
        return True

    async def _apply(
        self,
        tenant_id: str,
        user_id: str | None,
        changes: list[tuple[ParsedDocument, Change]],
        change_note: str | None,
        *,
        deletions: Sequence[PolicyDocument] = (),
    ) -> list[LintWarning]:
        """Write new document versions and one new policy set version, atomically."""
        tenant = await self.session.scalar(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
        )
        if tenant is None:
            raise NotFoundError("tenant not found")
        current_psv = await self.current_set(tenant_id)
        members = {(d.kind, d.name): (d, v) for d, v in await self.members(current_psv)}

        # Lint the resulting set before writing anything.
        resulting = {key: v.content for key, (_, v) in members.items()}
        for doc, _ in changes:
            resulting[(doc.kind, doc.name)] = doc.content
        for d in deletions:
            resulting.pop((d.kind, d.name), None)
        errors, warnings = lint(
            resulting.values(), known_agent_ids=await self._agent_ids(tenant_id)
        )
        if errors:
            raise _invalid(errors)

        now = _now()
        version_ids = {key: v.id for key, (_, v) in members.items()}
        summary: list[dict[str, str]] = []
        for doc, change in changes:
            document = await self._by_name(tenant_id, doc.kind, doc.name, lock=True)
            if document is None:
                document = PolicyDocument(
                    id=new_id("pol"), tenant_id=tenant_id, kind=doc.kind, name=doc.name,
                    deleted_at=None, created_at=now,
                )  # fmt: skip
                self.session.add(document)
                await self.session.flush()
                number = 1
            else:
                document.deleted_at = None
                number = (await self._latest_version(document.id)).version + 1
            version = PolicyDocumentVersion(
                id=new_id("pdv"),
                document_id=document.id,
                version=number,
                content=doc.content,
                source_yaml=doc.source_yaml,
                change_note=change_note,
                created_by=user_id,
                created_at=now,
            )
            self.session.add(version)
            version_ids[(doc.kind, doc.name)] = version.id
            summary.append(
                {"kind": doc.kind, "name": doc.name, "change": change, "version": str(number)}
            )
        for document in deletions:
            document.deleted_at = now
            version_ids.pop((document.kind, document.name), None)
            summary.append({"kind": document.kind, "name": document.name, "change": "deleted"})

        number = (current_psv.version + 1) if current_psv else 1
        psv = PolicySetVersion(
            id=new_id("psv"),
            tenant_id=tenant_id,
            version=number,
            document_version_ids=sorted(version_ids.values()),
            created_by=user_id,
            created_at=now,
        )
        self.session.add(psv)
        await self.session.flush()
        tenant.current_policy_set_version_id = psv.id
        await self.session.flush()

        await self.audit.record(
            tenant_id=tenant_id,
            event_type="policy.changed",
            actor_type="user" if user_id else "system",
            actor_id=user_id or "policy-pack",
            subject_type="policy_set",
            subject_id=psv.id,
            data={"policy_set_version": number, "documents": summary, "change_note": change_note},
        )
        if user_id is not None:
            await self.events.emit(
                tenant_id=tenant_id,
                event_type="policy.changed",
                data={
                    "policy_set_version": number,
                    "changed_by": user_id,
                    "documents": [
                        {"kind": s["kind"], "name": s["name"], "change": s["change"]}
                        for s in summary
                    ],
                },
            )
        return warnings

    # ================================================================ agent roles

    async def roles_of(self, agent_ids: Sequence[str]) -> dict[str, list[str]]:
        if not agent_ids:
            return {}
        rows = await self.session.execute(
            select(AgentRole.agent_id, PolicyDocument.name)
            .join(PolicyDocument, PolicyDocument.id == AgentRole.role_document_id)
            .where(AgentRole.agent_id.in_(list(agent_ids)))
            .order_by(PolicyDocument.name)
        )
        out: dict[str, list[str]] = {a: [] for a in agent_ids}
        for agent_id, name in rows.all():
            out[agent_id].append(name)
        return out

    async def set_agent_roles(
        self, tenant_id: str, user_id: str | None, agent: Agent, roles: Sequence[str]
    ) -> list[str]:
        """Replace the agent's roles. Returns warnings (e.g. limited by the parent)."""
        documents = {}
        for name in roles:
            document = await self._by_name(tenant_id, "Role", name)
            if document is None or document.deleted_at is not None:
                raise ValidationFailedError(
                    f"unknown role {name!r}",
                    errors=[{"pointer": "/roles", "message": f"unknown role {name}"}],
                )
            documents[name] = document
        before = (await self.roles_of([agent.id]))[agent.id]
        await self.session.execute(delete(AgentRole).where(AgentRole.agent_id == agent.id))
        now = _now()
        for document in documents.values():
            self.session.add(
                AgentRole(
                    agent_id=agent.id,
                    role_document_id=document.id,
                    granted_by=user_id,
                    granted_at=now,
                )
            )
        await self.session.flush()
        warnings: list[str] = []
        if agent.parent_id is not None:
            parent_roles = set((await self.roles_of([agent.parent_id]))[agent.parent_id])
            extra = sorted(set(roles) - parent_roles)
            if extra:
                warnings.append(
                    f"roles {', '.join(extra)} are not held by the parent agent: a child never "
                    "does more than its parent, so grants beyond the parent's have no effect"
                )
        await self.audit.record(
            tenant_id=tenant_id,
            event_type="agent.roles_changed",
            actor_type="user" if user_id else "system",
            actor_id=user_id or "system",
            subject_type="agent",
            subject_id=agent.id,
            data={"before": before, "after": sorted(roles)},
        )
        return warnings

    # ================================================================ evaluation

    async def agent_context(self, agent: Agent) -> AgentContext:
        chain: list[Agent] = []
        current = agent
        while current.parent_id is not None and len(chain) < 3:
            parent = await self.session.get(Agent, current.parent_id)
            if parent is None:
                break
            chain.append(parent)
            current = parent
        roles = await self.roles_of([agent.id, *(a.id for a in chain)])

        def context(a: Agent) -> AgentContext:
            return AgentContext(a.id, tuple(roles[a.id]), a.root_id, a.enforcement_mode)

        ancestors = tuple(context(a) for a in chain)
        own = context(agent)
        return AgentContext(own.agent_id, own.roles, own.root_id, own.enforcement_mode, ancestors)

    async def label_lookup(self, tenant_id: str) -> Any:
        """Resource -> (environment, sensitivity), read once per service instance.

        A service lives for one request (one transaction), so the policy check and the risk
        assessment of the same proposal see the same targets and labels (18.8).
        """
        if tenant_id in self._labels:
            return self._labels[tenant_id]
        targets = (
            await self.session.scalars(select(Target).where(Target.tenant_id == tenant_id))
        ).all()
        labels = (
            await self.session.scalars(
                select(ResourceLabel)
                .where(ResourceLabel.tenant_id == tenant_id)
                .order_by(ResourceLabel.priority.desc(), ResourceLabel.pattern)
            )
        ).all()
        by_name = {(t.kind, t.name): t for t in targets}

        def lookup(resource: str) -> tuple[str | None, str]:
            kind, _, rest = resource.partition(":")
            name = rest.split(":", 1)[0]
            if kind == "http":
                name = rest.split("://", 1)[-1].split("/", 1)[0]
            target = by_name.get((kind, name))
            environment = target.environment if target else None
            sensitivity = target.sensitivity if target else "internal"
            for label in labels:  # highest priority first
                if glob(label.pattern).match(resource):
                    environment = label.environment or environment
                    sensitivity = label.sensitivity or sensitivity
                    break
            return environment, sensitivity

        self._labels[tenant_id] = lookup
        return lookup

    async def evaluate(
        self,
        tenant_id: str,
        agent: Agent,
        action: ActionInput,
        *,
        enforcement_mode: str | None = None,
        delegation_chain: Sequence[str] = (),
        draft_source_yaml: str | None = None,
    ) -> PolicyResult:
        if draft_source_yaml:
            outcome = await self.validate(tenant_id, draft_source_yaml)
            if not outcome.valid:
                raise _invalid(outcome.errors)
            members = await self.members(await self.current_set(tenant_id))
            current = {(d.kind, d.name): (v.content, v.version) for d, v in members}
            for doc in parse_documents(draft_source_yaml).documents:
                previous = current.get((doc.kind, doc.name))
                current[(doc.kind, doc.name)] = (doc.content, previous[1] + 1 if previous else 1)
            compiled = CompiledPolicySet(list(current.values()), version=None)
        else:
            compiled = await self.compiled(tenant_id)
        context = await self.agent_context(agent)
        if enforcement_mode is not None:
            context = AgentContext(
                context.agent_id,
                context.roles,
                context.root_id,
                enforcement_mode,
                context.ancestors,
            )
        chain_contexts = []
        for other_id in delegation_chain:
            other = await self.session.get(Agent, other_id)
            if other is not None and other.tenant_id == tenant_id:
                chain_contexts.append(await self.agent_context(other))
        return compiled.evaluate(
            context,
            action,
            labels=await self.label_lookup(tenant_id),
            delegation_chain=tuple(chain_contexts),
        )

    # ================================================================ helpers

    def _single(self, source_yaml: str) -> ParsedDocument:
        parsed = parse_documents(source_yaml, single=True)
        if not parsed.ok:
            raise _invalid(parsed.errors)
        return parsed.documents[0]

    async def _by_name(
        self, tenant_id: str, kind: str, name: str, *, lock: bool = False
    ) -> PolicyDocument | None:
        stmt = select(PolicyDocument).where(
            PolicyDocument.tenant_id == tenant_id,
            PolicyDocument.kind == kind,
            PolicyDocument.name == name,
        )
        if lock:
            stmt = stmt.with_for_update()
        return await self.session.scalar(stmt)

    async def _document(
        self, tenant_id: str, policy_id: str, *, lock: bool = False, include_deleted: bool = False
    ) -> PolicyDocument:
        stmt = select(PolicyDocument).where(
            PolicyDocument.id == policy_id, PolicyDocument.tenant_id == tenant_id
        )
        if not include_deleted:
            stmt = stmt.where(PolicyDocument.deleted_at.is_(None))
        if lock:
            stmt = stmt.with_for_update()
        document = await self.session.scalar(stmt)
        if document is None:
            raise NotFoundError(f"policy document {policy_id} not found")
        return document

    async def _latest_version(self, document_id: str) -> PolicyDocumentVersion:
        version = await self.session.scalar(
            select(PolicyDocumentVersion)
            .where(PolicyDocumentVersion.document_id == document_id)
            .order_by(PolicyDocumentVersion.version.desc())
            .limit(1)
        )
        if version is None:  # pragma: no cover - every document has a first version
            raise NotFoundError("document has no versions")
        return version
