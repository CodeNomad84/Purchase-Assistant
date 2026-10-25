from fastapi import APIRouter, Request
from sqlalchemy import select

from procurement.api.deps import PrincipalDep, SessionDep
from procurement.core.errors import AppError, ErrorCode
from procurement.models import Role, User, UserRoleAssignment
from procurement.schemas.dashboard import DashboardOut, DevUserOut, MeOut
from procurement.services.dashboard import build_dashboard

router = APIRouter(prefix="/api/v1", tags=["v1"])

DASHBOARD_PERMISSION = "catalog.read"


@router.get("/dev/users", response_model=list[DevUserOut])
async def dev_users(request: Request, session: SessionDep) -> list[DevUserOut]:
    """Lists seeded users for the development user switcher. Disabled with dev auth."""
    if not request.app.state.settings.dev_auth_enabled:
        raise AppError(ErrorCode.NOT_FOUND, "Not found")
    rows = (
        await session.execute(
            select(User.email, User.display_name, Role.name)
            .join(UserRoleAssignment, UserRoleAssignment.user_id == User.id)
            .join(Role, Role.id == UserRoleAssignment.role_id)
            .where(User.is_active)
            .order_by(User.email, Role.name)
        )
    ).all()
    users: dict[str, DevUserOut] = {}
    for email, name, role in rows:
        current = users.get(email)
        roles = [*current.roles, role] if current else [role]
        users[email] = DevUserOut(email=email, display_name=name, roles=roles)
    return list(users.values())


@router.get("/me", response_model=MeOut)
async def me(principal: PrincipalDep) -> MeOut:
    return MeOut(
        user_id=principal.user_id,
        email=principal.email,
        display_name=principal.display_name,
        organization_id=principal.organization_id,
        organization_name=principal.organization_name,
        roles=sorted(principal.roles),
        permissions=sorted(principal.permissions),
        auth_mode=principal.auth_mode,
    )


@router.get("/dashboard", response_model=DashboardOut)
async def dashboard(principal: PrincipalDep, session: SessionDep) -> DashboardOut:
    principal.require(DASHBOARD_PERMISSION)
    return await build_dashboard(session, principal.organization_id)
