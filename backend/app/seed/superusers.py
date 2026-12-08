"""Demo super users: one bank user with every bank role and one Acme user with every client role, for exploring the whole app
with a single sign-in per side. Bank and client users are separate realms, so one login cannot be both.

Separation of duties still applies: nobody approves their own request, so a second person (for example acme.approver or
bankadmin2) approves what a super user submits. Only for synthetic demo data; never part of a production seed.

    python -m app.seed.superusers        # adds them to an existing database (idempotent)
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import encrypt, hash_password
from app.platform import audit, catalog
from app.platform.models import Company, Role, User, UserRole

SUPERUSERS = [
    {"login": "bank.super", "realm": "bank", "first": "Sam", "last": "Super", "roles": list(catalog.BANK_ROLES)},
    {"login": "acme.super", "realm": "client", "first": "Alex", "last": "Super", "roles": list(catalog.CLIENT_ROLES), "company": "ACME"},
]


async def ensure_superusers(s: AsyncSession) -> list[str]:
    from app.seed.generator import PASSWORD, totp_secret
    roles = {(r.realm, r.code): r for r in (await s.execute(select(Role).where(Role.company_id.is_(None)))).scalars()}
    made = []
    for d in SUPERUSERS:
        company_id = None
        if d.get("company"):
            comp = (await s.execute(select(Company).where(Company.company_code == d["company"]))).scalars().first()
            if comp is None:
                continue
            company_id = comp.id
        u = (await s.execute(select(User).where(User.login_id == d["login"]))).scalars().first()
        if u is None:
            u = User(realm=d["realm"], company_id=company_id, login_id=d["login"], password_hash=hash_password(get_settings().seed_password or PASSWORD),
                     totp_secret_enc=encrypt(totp_secret(d["login"])), first_name=d["first"], last_name=d["last"],
                     email=f"{d['login']}@example.com", phone="+15550199000" if d["realm"] == "client" else None, status="active",
                     preferences_json={}, field_meta_json={})
            s.add(u)
            await s.flush()
            made.append(d["login"])
        have = set((await s.execute(select(UserRole.role_id).where(UserRole.user_id == u.id))).scalars())
        for code in d["roles"]:
            r = roles.get((d["realm"], code))
            if r and r.id not in have:
                s.add(UserRole(user_id=u.id, role_id=r.id))
        await audit.record(s, "seed.superuser", entity_type="user", entity_id=u.id, company_id=company_id,
                           summary=f"Demo super user {d['login']} has every {d['realm']} role")
    await s.flush()
    return made


async def _main() -> None:
    from app.core.db import sessionmaker
    async with sessionmaker()() as s:
        made = await ensure_superusers(s)
        await s.commit()
    print("Created:", ", ".join(made) or "nothing new (roles brought up to date)")


if __name__ == "__main__":
    asyncio.run(_main())
