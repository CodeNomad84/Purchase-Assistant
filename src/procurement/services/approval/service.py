"""Review & approval of a comparison recommendation.

Server-side guarantees (the UI only mirrors them):
* a request freezes what reviewers are shown (payload + SHA-256) and the route that applies
  (steps are copied from the policy at submission; later policy edits never alter a request);
* every decision re-checks, inside a row lock, the actor's live permission, active membership
  (via the principal), role, department, the step/request state, and that the decided payload is
  the request's payload;
* requesters cannot approve their own request when the route forbids it;
* decisions are append-only (database trigger); superseding a request never edits them;
* repeated submissions return the open request; double decisions are refused.
An approved request approves the recommendation only. It does not create a purchase order.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from procurement.api.deps import Principal
from procurement.core.clock import utcnow
from procurement.core.errors import AppError, ErrorCode
from procurement.models import (
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalStep,
    ApprovalStepDecision,
    AuditLog,
    Comparison,
    OrganizationMembership,
    Permission,
    Role,
    RolePermission,
    User,
    UserRoleAssignment,
)
from procurement.models.enums import (
    ApprovalRequestStatus,
    ApprovalStepStatus,
    InquiryStatus,
    MembershipStatus,
    StepDecision,
)
from procurement.repositories.commercial import payload_digest
from procurement.schemas.approval import (
    ApprovalListItem,
    ApprovalOut,
    DecideStep,
    DecisionOut,
    HistoryEvent,
    PolicyIn,
    PolicyOut,
    PolicyStep,
    PolicyStepOut,
    ReviewerRole,
    StepOut,
    SubmitForApproval,
)
from procurement.services.administration.catalogue import TEMPLATES_BY_KEY
from procurement.services.comparison.service import ComparisonService
from procurement.services.rfq import lifecycle

REVIEW = "approval.review"
SUBMIT = "approval.submit"
READ_ALL = "approval.read_all"
CONFIGURE = "organization.configure"
DEFAULT_ROUTE_ROLE_KEY = "procurement_manager"


class ApprovalService:
    def __init__(self, session: AsyncSession, principal: Principal) -> None:
        self._s = session
        self._p = principal
        self._org = principal.organization_id

    # ------------------------------------------------------------------ policy
    async def get_policy(self) -> PolicyOut:
        if not ({READ_ALL, CONFIGURE} & self._p.permissions):
            raise AppError(ErrorCode.FORBIDDEN, f"Missing permission: {READ_ALL}")
        return await self._policy_out()

    async def set_policy(self, body: PolicyIn) -> PolicyOut:
        self._p.require(CONFIGURE)
        roles = {
            r.id: r
            for r in (await self._s.execute(select(Role).where(Role.organization_id == self._org)))
            .scalars()
            .all()
        }
        for step in body.steps:
            if step.role_id not in roles:
                raise AppError(ErrorCode.NOT_FOUND, "Role not found")
        review_roles = await self._roles_with_review_permission()
        for step in body.steps:
            if step.role_id not in review_roles:
                raise AppError(
                    ErrorCode.VALIDATION_FAILED,
                    f"Role '{roles[step.role_id].name}' does not carry the {REVIEW} permission, "
                    "so its members could never decide this step.",
                )
        current = (
            await self._s.execute(
                select(ApprovalPolicy)
                .where(ApprovalPolicy.organization_id == self._org, ApprovalPolicy.is_active)
                .with_for_update()
            )
        ).scalar_one_or_none()
        steps_json = [s.model_dump(mode="json", exclude={"expected_version"}) for s in body.steps]
        if current is None:
            if body.expected_version is not None:
                raise AppError(ErrorCode.COMPARISON_CONFLICT, "No policy exists to replace.")
            self._s.add(
                ApprovalPolicy(
                    organization_id=self._org,
                    name=body.name,
                    block_self_approval=body.block_self_approval,
                    steps=steps_json,
                    updated_by_user_id=self._p.user_id,
                )
            )
        else:
            if body.expected_version != current.version:
                raise AppError(
                    ErrorCode.COMPARISON_CONFLICT,
                    f"The route was changed by someone else (current version {current.version}).",
                )
            current.name = body.name
            current.block_self_approval = body.block_self_approval
            current.steps = steps_json
            current.version += 1
            current.updated_by_user_id = self._p.user_id
        self._audit(
            "approval.policy.updated",
            "approval_policy",
            None,
            {"stages": len({s.stage for s in body.steps}), "steps": len(body.steps)},
        )
        await self._s.commit()
        return await self._policy_out()

    # ------------------------------------------------------------------ submit
    async def submit(
        self, body: SubmitForApproval, idempotency_key: str | None
    ) -> tuple[ApprovalOut, bool]:
        self._p.require(SUBMIT)
        if idempotency_key is not None:
            existing = await self._by_key(idempotency_key)
            if existing is not None:
                if existing.comparison_id != body.comparison_id:
                    raise AppError(
                        ErrorCode.APPROVAL_INVALID_STATE,
                        "That idempotency key was used for a different request.",
                    )
                return await self._render(existing), False
        comparison = (
            await self._s.execute(
                select(Comparison)
                .where(Comparison.organization_id == self._org, Comparison.id == body.comparison_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if comparison is None:
            raise AppError(ErrorCode.NOT_FOUND, "Comparison not found")
        pending = await self._pending_for(comparison.id)
        if pending is not None:  # repeated submission: return the open request, create nothing
            return await self._render(pending), False
        inquiry = await lifecycle.lock_inquiry(self._s, self._org, comparison.inquiry_id)
        if inquiry.status is not InquiryStatus.EVALUATION:
            raise AppError(
                ErrorCode.RFQ_INVALID_STATE,
                f"Request {inquiry.reference} is {lifecycle.describe(inquiry.status)}; only a "
                "request under evaluation can be submitted for approval.",
            )
        if comparison.version != body.expected_version:
            raise AppError(
                ErrorCode.COMPARISON_CONFLICT,
                f"The comparison changed (current version {comparison.version}). Review it again.",
            )
        if comparison.recommended_quote_id is None:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE,
                "Record a recommendation before submitting for review.",
            )
        view = await ComparisonService(self._s, self._p).render(comparison)
        chosen = next(
            (
                e
                for g in view.result.groups
                for e in g.entries
                if e.quote_id == comparison.recommended_quote_id
            ),
            None,
        )
        if chosen is None or not chosen.recommendable:
            raise AppError(
                ErrorCode.NOT_RECOMMENDABLE,
                "The recommended quotation is no longer eligible (for example it has expired).",
            )
        policy = await self._effective_policy()
        for step in policy.steps:
            eligible = await self._eligible_reviewers(step.role_id, step.department)
            if policy.block_self_approval:
                eligible.discard(self._p.user_id)
            if len(eligible) < step.required_approvals:
                raise AppError(
                    ErrorCode.APPROVAL_INVALID_STATE,
                    f"Step '{step.name}' needs {step.required_approvals} eligible reviewer(s) "
                    f"but only {len(eligible)} are available. Ask an administrator to adjust the "
                    "approval route or the member roles.",
                )
        payload = view.model_dump(
            mode="json", exclude={"approvals", "created_at", "updated_at", "created_by_user_id"}
        )
        request = ApprovalRequest(
            organization_id=self._org,
            comparison_id=comparison.id,
            comparison_version=comparison.version,
            payload=payload,
            payload_sha256=payload_digest(payload),
            policy_version=policy.version or 0,
            block_self_approval=policy.block_self_approval,
            requested_by_user_id=self._p.user_id,
            note=body.note,
            idempotency_key=idempotency_key,
        )
        self._s.add(request)
        try:
            await self._s.flush()
        except IntegrityError:
            await self._s.rollback()
            winner = await self._pending_for(body.comparison_id)
            if winner is None and idempotency_key is not None:
                winner = await self._by_key(idempotency_key)
            if winner is None:
                raise
            return await self._render(winner), False
        for position, step in enumerate(policy.steps, start=1):
            self._s.add(
                ApprovalStep(
                    organization_id=self._org,
                    request_id=request.id,
                    position=position,
                    stage=step.stage,
                    name=step.name,
                    role_id=step.role_id,
                    department=step.department,
                    required_approvals=step.required_approvals,
                    status=ApprovalStepStatus.ACTIVE
                    if step.stage == 1
                    else ApprovalStepStatus.WAITING,
                )
            )
        lifecycle.move(
            self._s,
            inquiry,
            InquiryStatus.APPROVAL_PENDING,
            actor=lifecycle.Actor.SYSTEM,
            actor_user_id=self._p.user_id,
            trigger="approval_submitted",
            extra={"approval_request_id": str(request.id)},
        )
        self._audit(
            "approval.request.submitted",
            "approval_request",
            request.id,
            {
                "comparison_id": str(comparison.id),
                "comparison_version": comparison.version,
                "payload_sha256": request.payload_sha256,
                "steps": len(policy.steps),
            },
        )
        await self._s.commit()
        return await self._render(request), True

    # ------------------------------------------------------------------ decide
    async def decide(
        self, request_id: uuid.UUID, step_id: uuid.UUID, body: DecideStep
    ) -> ApprovalOut:
        self._p.require(REVIEW)
        request = (
            await self._s.execute(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.organization_id == self._org, ApprovalRequest.id == request_id
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if request is None or not await self._visible(request):
            raise AppError(ErrorCode.NOT_FOUND, "Approval request not found")
        steps = await self._steps(request.id, lock=True)
        step = next((s for s in steps if s.id == step_id), None)
        if step is None:
            raise AppError(ErrorCode.NOT_FOUND, "Approval step not found")
        if request.status is not ApprovalRequestStatus.PENDING:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE,
                f"This request is already {request.status.value.replace('_', ' ')}.",
            )
        comparison = (
            await self._s.execute(
                select(Comparison).where(
                    Comparison.organization_id == self._org,
                    Comparison.id == request.comparison_id,
                )
            )
        ).scalar_one()
        if comparison.version != request.comparison_version:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE,
                "The comparison changed after submission; this request is out of date.",
            )
        if body.payload_sha256 != request.payload_sha256:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE,
                "The data you reviewed is not the data of this request. Reload and review again.",
            )
        if step.status is not ApprovalStepStatus.ACTIVE:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE, "This step is not awaiting a decision."
            )
        await self._require_eligible(request, step)
        already = (
            await self._s.execute(
                select(ApprovalStepDecision.id).where(
                    ApprovalStepDecision.organization_id == self._org,
                    ApprovalStepDecision.step_id == step.id,
                    ApprovalStepDecision.actor_user_id == self._p.user_id,
                )
            )
        ).scalar_one_or_none()
        if already is not None:
            raise AppError(ErrorCode.DUPLICATE_DECISION, "You have already decided on this step.")
        self._s.add(
            ApprovalStepDecision(
                organization_id=self._org,
                request_id=request.id,
                step_id=step.id,
                actor_user_id=self._p.user_id,
                decision=body.decision,
                comment=body.comment,
                payload_sha256=request.payload_sha256,
            )
        )
        try:
            await self._s.flush()
        except IntegrityError as exc:
            await self._s.rollback()
            raise AppError(
                ErrorCode.DUPLICATE_DECISION, "You have already decided on this step."
            ) from exc
        self._audit(
            "approval.decision.recorded",
            "approval_request",
            request.id,
            {"step": step.name, "decision": body.decision.value},
        )
        if body.decision is StepDecision.APPROVED:
            await self._advance(request, steps, step)
        else:
            request.status = (
                ApprovalRequestStatus.REJECTED
                if body.decision is StepDecision.REJECTED
                else ApprovalRequestStatus.CHANGES_REQUESTED
            )
            request.completed_at = utcnow()
            for s in steps:
                if s.status is not ApprovalStepStatus.APPROVED:
                    s.status = ApprovalStepStatus.CLOSED
            self._audit(
                f"approval.request.{request.status.value}", "approval_request", request.id, {}
            )
        follows = {
            ApprovalRequestStatus.APPROVED: InquiryStatus.APPROVED,
            ApprovalRequestStatus.REJECTED: InquiryStatus.REJECTED,
            ApprovalRequestStatus.CHANGES_REQUESTED: InquiryStatus.EVALUATION,
        }.get(request.status)
        if follows is not None:
            await lifecycle.system_move(
                self._s,
                self._org,
                comparison.inquiry_id,
                follows,
                actor_user_id=self._p.user_id,
                trigger=f"approval_{request.status.value}",
                only_from=(InquiryStatus.APPROVAL_PENDING,),
                extra={"approval_request_id": str(request.id)},
            )
        await self._s.commit()
        return await self._render(request)

    async def _advance(
        self, request: ApprovalRequest, steps: Sequence[ApprovalStep], step: ApprovalStep
    ) -> None:
        count = (
            await self._s.execute(
                select(func.count())
                .select_from(ApprovalStepDecision)
                .where(
                    ApprovalStepDecision.organization_id == self._org,
                    ApprovalStepDecision.step_id == step.id,
                    ApprovalStepDecision.decision == StepDecision.APPROVED,
                )
            )
        ).scalar_one()
        if count < step.required_approvals:
            return
        step.status = ApprovalStepStatus.APPROVED
        stage_done = all(
            s.status is ApprovalStepStatus.APPROVED for s in steps if s.stage == step.stage
        )
        if not stage_done:
            return
        later = [s for s in steps if s.stage > step.stage]
        if later:
            next_stage = min(s.stage for s in later)
            for s in later:
                if s.stage == next_stage:
                    s.status = ApprovalStepStatus.ACTIVE
            return
        request.status = ApprovalRequestStatus.APPROVED
        request.completed_at = utcnow()
        self._audit(
            "approval.request.approved",
            "approval_request",
            request.id,
            {"payload_sha256": request.payload_sha256},
        )

    # ------------------------------------------------------------------ reads
    async def list_requests(self, scope: str | None) -> list[ApprovalListItem]:
        requests = (
            (
                await self._s.execute(
                    select(ApprovalRequest)
                    .where(ApprovalRequest.organization_id == self._org)
                    .order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id)
                    .limit(300)
                )
            )
            .scalars()
            .all()
        )
        items: list[ApprovalListItem] = []
        for r in requests:
            steps = await self._steps(r.id)
            can_act = False
            if r.status is ApprovalRequestStatus.PENDING:
                for s in steps:
                    if await self._step_actionable(r, s):
                        can_act = True
                        break
            mine = r.requested_by_user_id == self._p.user_id
            if scope == "pending_for_me" and not can_act:
                continue
            if scope == "requested_by_me" and not mine:
                continue
            if scope == "all":
                if READ_ALL not in self._p.permissions:
                    raise AppError(ErrorCode.FORBIDDEN, f"Missing permission: {READ_ALL}")
            elif not (READ_ALL in self._p.permissions or mine or await self._visible(r, steps)):
                continue
            recommendation = r.payload.get("recommendation") or {}
            comparison_title = (
                await self._s.execute(
                    select(Comparison.title).where(
                        Comparison.organization_id == self._org,
                        Comparison.id == r.comparison_id,
                    )
                )
            ).scalar_one_or_none()
            items.append(
                ApprovalListItem(
                    id=r.id,
                    comparison_id=r.comparison_id,
                    inquiry_reference=str(r.payload.get("inquiry_reference", "")),
                    title=comparison_title,
                    supplier_name=recommendation.get("supplier_name"),
                    status=r.status.value,
                    requested_by_name=await self._name(r.requested_by_user_id),
                    created_at=r.created_at,
                    active_steps=[s.name for s in steps if s.status is ApprovalStepStatus.ACTIVE],
                    can_act=can_act,
                )
            )
        return items

    async def get(self, request_id: uuid.UUID) -> ApprovalOut:
        request = (
            await self._s.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.organization_id == self._org, ApprovalRequest.id == request_id
                )
            )
        ).scalar_one_or_none()
        if request is None or not (
            READ_ALL in self._p.permissions
            or request.requested_by_user_id == self._p.user_id
            or await self._visible(request)
        ):
            raise AppError(ErrorCode.NOT_FOUND, "Approval request not found")
        return await self._render(request)

    # ------------------------------------------------------------------ internals
    def _audit(
        self, action: str, entity_type: str, entity_id: uuid.UUID | None, details: dict[str, Any]
    ) -> None:
        self._s.add(
            AuditLog(
                organization_id=self._org,
                actor_user_id=self._p.user_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=details,
            )
        )

    async def _pending_for(self, comparison_id: uuid.UUID) -> ApprovalRequest | None:
        return (
            await self._s.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.organization_id == self._org,
                    ApprovalRequest.comparison_id == comparison_id,
                    ApprovalRequest.status == ApprovalRequestStatus.PENDING,
                )
            )
        ).scalar_one_or_none()

    async def _by_key(self, key: str) -> ApprovalRequest | None:
        return (
            await self._s.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.organization_id == self._org,
                    ApprovalRequest.idempotency_key == key,
                )
            )
        ).scalar_one_or_none()

    async def _steps(self, request_id: uuid.UUID, *, lock: bool = False) -> list[ApprovalStep]:
        stmt = (
            select(ApprovalStep)
            .where(ApprovalStep.organization_id == self._org, ApprovalStep.request_id == request_id)
            .order_by(ApprovalStep.position)
        )
        if lock:
            stmt = stmt.with_for_update()
        return list((await self._s.execute(stmt)).scalars().all())

    async def _name(self, user_id: uuid.UUID) -> str:
        return (
            await self._s.execute(select(User.display_name).where(User.id == user_id))
        ).scalar_one_or_none() or ""

    async def _my_role_ids(self) -> set[uuid.UUID]:
        return set(
            (
                await self._s.execute(
                    select(UserRoleAssignment.role_id).where(
                        UserRoleAssignment.organization_id == self._org,
                        UserRoleAssignment.user_id == self._p.user_id,
                    )
                )
            ).scalars()
        )

    async def _my_department(self) -> str | None:
        return (
            await self._s.execute(
                select(OrganizationMembership.department).where(
                    OrganizationMembership.organization_id == self._org,
                    OrganizationMembership.user_id == self._p.user_id,
                    OrganizationMembership.status == MembershipStatus.ACTIVE,
                )
            )
        ).scalar_one_or_none()

    @staticmethod
    def _dept_ok(required: str | None, actual: str | None) -> bool:
        return required is None or (
            actual is not None and actual.strip().casefold() == required.strip().casefold()
        )

    async def _holds(self, step: ApprovalStep) -> bool:
        return step.role_id in await self._my_role_ids() and self._dept_ok(
            step.department, await self._my_department()
        )

    async def _require_eligible(self, request: ApprovalRequest, step: ApprovalStep) -> None:
        if request.block_self_approval and request.requested_by_user_id == self._p.user_id:
            raise AppError(
                ErrorCode.APPROVAL_NOT_ELIGIBLE, "You cannot approve a request you submitted."
            )
        if not await self._holds(step):
            raise AppError(
                ErrorCode.APPROVAL_NOT_ELIGIBLE,
                "This step is assigned to a different role or department.",
            )

    async def _step_actionable(self, request: ApprovalRequest, step: ApprovalStep) -> bool:
        if (
            step.status is not ApprovalStepStatus.ACTIVE
            or REVIEW not in self._p.permissions
            or (request.block_self_approval and request.requested_by_user_id == self._p.user_id)
            or not await self._holds(step)
        ):
            return False
        done = (
            await self._s.execute(
                select(ApprovalStepDecision.id).where(
                    ApprovalStepDecision.organization_id == self._org,
                    ApprovalStepDecision.step_id == step.id,
                    ApprovalStepDecision.actor_user_id == self._p.user_id,
                )
            )
        ).scalar_one_or_none()
        return done is None

    async def _visible(
        self, request: ApprovalRequest, steps: Sequence[ApprovalStep] | None = None
    ) -> bool:
        """Requester, read-all holders, and reviewers named by the route can see a request."""
        if request.requested_by_user_id == self._p.user_id or READ_ALL in self._p.permissions:
            return True
        for step in steps if steps is not None else await self._steps(request.id):
            if await self._holds(step):
                return True
        return False

    async def _roles_with_review_permission(self) -> set[uuid.UUID]:
        return set(
            (
                await self._s.execute(
                    select(RolePermission.role_id)
                    .join(Permission, Permission.id == RolePermission.permission_id)
                    .join(Role, Role.id == RolePermission.role_id)
                    .where(Role.organization_id == self._org, Permission.code == REVIEW)
                )
            ).scalars()
        )

    async def _eligible_reviewers(
        self, role_id: uuid.UUID, department: str | None
    ) -> set[uuid.UUID]:
        rows = (
            await self._s.execute(
                select(UserRoleAssignment.user_id, OrganizationMembership.department)
                .join(
                    OrganizationMembership,
                    (OrganizationMembership.organization_id == UserRoleAssignment.organization_id)
                    & (OrganizationMembership.user_id == UserRoleAssignment.user_id),
                )
                .join(User, User.id == UserRoleAssignment.user_id)
                .where(
                    UserRoleAssignment.organization_id == self._org,
                    UserRoleAssignment.role_id == role_id,
                    OrganizationMembership.status == MembershipStatus.ACTIVE,
                    User.is_active,
                )
            )
        ).all()
        candidates = {uid for uid, dept in rows if self._dept_ok(department, dept)}
        if not candidates:
            return set()
        can_review = set(
            (
                await self._s.execute(
                    select(UserRoleAssignment.user_id)
                    .join(
                        RolePermission,
                        RolePermission.role_id == UserRoleAssignment.role_id,
                    )
                    .join(Permission, Permission.id == RolePermission.permission_id)
                    .where(
                        UserRoleAssignment.organization_id == self._org,
                        UserRoleAssignment.user_id.in_(candidates),
                        Permission.code == REVIEW,
                    )
                )
            ).scalars()
        )
        return candidates & can_review

    async def _effective_policy(self) -> "_Route":
        row = (
            await self._s.execute(
                select(ApprovalPolicy).where(
                    ApprovalPolicy.organization_id == self._org, ApprovalPolicy.is_active
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            return _Route(
                name=row.name,
                version=row.version,
                block_self_approval=row.block_self_approval,
                steps=[PolicyStep.model_validate(s) for s in row.steps],
            )
        template = TEMPLATES_BY_KEY[DEFAULT_ROUTE_ROLE_KEY]
        role = (
            await self._s.execute(
                select(Role).where(
                    Role.organization_id == self._org, Role.template_key == template.key
                )
            )
        ).scalar_one_or_none()
        if role is None:
            raise AppError(
                ErrorCode.APPROVAL_INVALID_STATE,
                "No approval route is configured and the default reviewer role does not exist. "
                "Ask an administrator to set up the approval route.",
            )
        return _Route(
            name="Default route",
            version=None,
            block_self_approval=True,
            steps=[PolicyStep(name=template.name, stage=1, role_id=role.id, required_approvals=1)],
        )

    async def _policy_out(self) -> PolicyOut:
        route = await self._effective_policy()
        names = dict(
            (
                await self._s.execute(
                    select(Role.id, Role.name).where(Role.organization_id == self._org)
                )
            ).all()
        )
        steps: list[PolicyStepOut] = []
        for s in route.steps:
            steps.append(
                PolicyStepOut(
                    name=s.name,
                    stage=s.stage,
                    role_id=s.role_id,
                    role_name=names.get(s.role_id, "?"),
                    department=s.department,
                    required_approvals=s.required_approvals,
                    eligible_reviewers=len(await self._eligible_reviewers(s.role_id, s.department)),
                )
            )
        review_roles = await self._roles_with_review_permission()
        return PolicyOut(
            reviewer_roles=[
                ReviewerRole(id=rid, name=names[rid])
                for rid in sorted(review_roles, key=lambda r: names.get(r, ""))
                if rid in names
            ],
            configured=route.version is not None,
            name=route.name,
            version=route.version,
            block_self_approval=route.block_self_approval,
            steps=steps,
        )

    async def _render(self, request: ApprovalRequest) -> ApprovalOut:
        steps = await self._steps(request.id)
        decisions = (
            await self._s.execute(
                select(ApprovalStepDecision, User.display_name)
                .join(User, User.id == ApprovalStepDecision.actor_user_id)
                .where(
                    ApprovalStepDecision.organization_id == self._org,
                    ApprovalStepDecision.request_id == request.id,
                )
                .order_by(ApprovalStepDecision.decided_at, ApprovalStepDecision.id)
            )
        ).all()
        role_names = dict(
            (
                await self._s.execute(
                    select(Role.id, Role.name).where(Role.organization_id == self._org)
                )
            ).all()
        )
        by_step: dict[uuid.UUID, list[DecisionOut]] = {}
        for d, name in decisions:
            by_step.setdefault(d.step_id, []).append(
                DecisionOut(
                    id=d.id,
                    actor_user_id=d.actor_user_id,
                    actor_name=name,
                    decision=d.decision,
                    comment=d.comment,
                    payload_sha256=d.payload_sha256,
                    decided_at=d.decided_at,
                )
            )
        step_by_id = {s.id: s for s in steps}
        comparison = (
            await self._s.execute(
                select(Comparison).where(
                    Comparison.organization_id == self._org,
                    Comparison.id == request.comparison_id,
                )
            )
        ).scalar_one()
        out_steps = []
        for s in steps:
            out_steps.append(
                StepOut(
                    id=s.id,
                    stage=s.stage,
                    name=s.name,
                    role_name=role_names.get(s.role_id, "?"),
                    department=s.department,
                    required_approvals=s.required_approvals,
                    status=s.status.value,
                    approvals=sum(
                        1 for d in by_step.get(s.id, []) if d.decision is StepDecision.APPROVED
                    ),
                    decisions=by_step.get(s.id, []),
                    can_decide=request.status is ApprovalRequestStatus.PENDING
                    and await self._step_actionable(request, s),
                )
            )
        history = [
            HistoryEvent(
                at=request.created_at,
                kind="submitted",
                actor_name=await self._name(request.requested_by_user_id),
                detail={"note": request.note, "comparison_version": request.comparison_version},
            )
        ]
        for d, name in decisions:
            history.append(
                HistoryEvent(
                    at=d.decided_at,
                    kind="decision",
                    actor_name=name,
                    detail={
                        "step": step_by_id[d.step_id].name,
                        "decision": d.decision.value,
                        "comment": d.comment,
                    },
                )
            )
        superseded = (
            await self._s.execute(
                select(AuditLog)
                .where(
                    AuditLog.organization_id == self._org,
                    AuditLog.entity_type == "approval_request",
                    AuditLog.entity_id == request.id,
                    AuditLog.action == "approval.request.superseded",
                )
                .order_by(AuditLog.created_at)
            )
        ).scalars()
        for log in superseded:
            history.append(
                HistoryEvent(
                    at=log.created_at,
                    kind="superseded",
                    actor_name=await self._name(log.actor_user_id) if log.actor_user_id else None,
                    detail={"reason": log.details.get("reason")},
                )
            )
        if request.completed_at and request.status is not ApprovalRequestStatus.SUPERSEDED:
            history.append(
                HistoryEvent(
                    at=request.completed_at,
                    kind="completed",
                    actor_name=None,
                    detail={"status": request.status.value},
                )
            )
        history.sort(key=lambda e: e.at)
        return ApprovalOut(
            id=request.id,
            comparison_id=request.comparison_id,
            comparison_version=request.comparison_version,
            comparison_is_current=comparison.version == request.comparison_version,
            inquiry_reference=str(request.payload.get("inquiry_reference", "")),
            status=request.status.value,
            requested_by_user_id=request.requested_by_user_id,
            requested_by_name=await self._name(request.requested_by_user_id),
            note=request.note,
            payload=request.payload,
            payload_sha256=request.payload_sha256,
            block_self_approval=request.block_self_approval,
            steps=out_steps,
            history=history,
            created_at=request.created_at,
            completed_at=request.completed_at,
        )


class _Route:
    def __init__(
        self,
        *,
        name: str,
        version: int | None,
        block_self_approval: bool,
        steps: list[PolicyStep],
    ) -> None:
        self.name, self.version = name, version
        self.block_self_approval = block_self_approval
        self.steps = sorted(steps, key=lambda s: s.stage)
