"""Organization administration API. The organization is always the principal's own."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.schemas.administration import (
    AssignRole,
    InviteMember,
    MemberOut,
    RolesOverview,
    UpdateMemberProfile,
)
from procurement.services.administration.members import MemberAdministration

router = APIRouter(prefix="/api/v1/organization", tags=["administration"])


async def _service(principal: PrincipalDep, session: SessionDep) -> MemberAdministration:
    return MemberAdministration(session, principal)


ServiceDep = Annotated[MemberAdministration, Depends(_service)]


@router.get("/members", response_model=list[MemberOut])
async def list_members(service: ServiceDep) -> list[MemberOut]:
    return await service.list_members()


@router.post("/members", response_model=MemberOut, status_code=201)
async def invite_member(body: InviteMember, service: ServiceDep) -> MemberOut:
    return await service.invite(body)


@router.put("/members/{user_id}", response_model=MemberOut)
async def update_member(
    user_id: uuid.UUID, body: UpdateMemberProfile, service: ServiceDep
) -> MemberOut:
    return await service.update_profile(user_id, body)


@router.post("/members/{user_id}/deactivate", response_model=MemberOut)
async def deactivate_member(user_id: uuid.UUID, service: ServiceDep) -> MemberOut:
    return await service.deactivate(user_id)


@router.post("/members/{user_id}/reactivate", response_model=MemberOut)
async def reactivate_member(user_id: uuid.UUID, service: ServiceDep) -> MemberOut:
    return await service.reactivate(user_id)


@router.post("/members/{user_id}/roles", response_model=MemberOut)
async def assign_role(user_id: uuid.UUID, body: AssignRole, service: ServiceDep) -> MemberOut:
    return await service.assign_role(user_id, body.role_id)


@router.post("/members/{user_id}/roles/{role_id}/revoke", response_model=MemberOut)
async def revoke_role(user_id: uuid.UUID, role_id: uuid.UUID, service: ServiceDep) -> MemberOut:
    return await service.revoke_role(user_id, role_id)


@router.get("/roles", response_model=RolesOverview)
async def roles_overview(service: ServiceDep) -> RolesOverview:
    return await service.roles_overview()
