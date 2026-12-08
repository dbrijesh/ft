"""Entitlement engine (spec 2.2, 5.2). Four layers; a user can act only if every layer allows it.

  1. bank grants the company a service           (company_service)
  2. company grants the service on an account    (company_account_service)
  3. role permissions plus user overrides        (role_permission, user_permission_override)
  4. limits: per-transaction / per-day / per-batch at company, account and user level; lowest wins
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.platform import catalog
from app.platform.models import (CompanyAccountService, CompanyService, LimitRule, Role, RolePermission, User,
                                 UserPermissionOverride, UserRole)


@dataclass
class Decision:
    allowed: bool
    reason: str = ""
    limit_remaining: int | None = None
    layer: int | None = None

    def __bool__(self) -> bool:
        return self.allowed


@dataclass
class Principal:
    user: User
    realm: str
    company_id: str | None
    session_id: str | None
    permissions: set[str] = field(default_factory=set)  # effective (after layers 1 and 3)
    role_permissions: set[str] = field(default_factory=set)  # layer 3 only
    services: dict[str, dict] = field(default_factory=dict)
    view_as: bool = False
    api_scopes: set[str] | None = None
    channel: str = "web"

    @property
    def id(self) -> str:
        return self.user.id

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    def has_any(self, perms: list[str]) -> bool:
        return any(p in self.permissions for p in perms)


# ---------- layer 3 ----------
async def role_permissions_for(session: AsyncSession, user: User) -> set[str]:
    rows = (await session.execute(
        select(RolePermission.permission).join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user.id))).scalars().all()
    perms = catalog.expand(set(rows))
    overrides = (await session.execute(select(UserPermissionOverride).where(UserPermissionOverride.user_id == user.id))).scalars().all()
    for o in overrides:
        if o.effect == "grant":
            perms |= catalog.expand([o.permission])
        else:
            perms -= catalog.expand([o.permission])
    return perms


async def company_services(session: AsyncSession, company_id: str, on: date | None = None) -> dict[str, dict]:
    on = on or date.today()
    rows = (await session.execute(select(CompanyService).where(CompanyService.company_id == company_id,
                                                               CompanyService.enabled.is_(True)))).scalars().all()
    out = {}
    for r in rows:
        if r.effective_from and r.effective_from > on:
            continue
        if r.effective_to and r.effective_to <= on:
            continue
        out[r.service_code] = r.settings_json or {}
    return out


def apply_service_layer(perms: set[str], services: dict[str, dict]) -> set[str]:
    return {p for p in perms if catalog.service_of(p) is None or catalog.service_of(p) in services}


async def resolve_principal(session: AsyncSession, user: User, *, company_id: str | None, session_id: str | None,
                            view_as_company_id: str | None = None, api_scopes: set[str] | None = None,
                            channel: str = "web") -> Principal:
    role_perms = await role_permissions_for(session, user)
    if view_as_company_id:
        # bank user viewing a client company: read-only view of everything the company holds
        services = await company_services(session, view_as_company_id)
        view_perms = {p for p in catalog.PERMISSIONS if p.endswith(".view") and not catalog.is_bank_permission(p)}
        view_perms |= {"reporting.report.run"}
        perms = apply_service_layer(view_perms, services)
        return Principal(user, "client", view_as_company_id, session_id, perms, role_perms, services, view_as=True, channel=channel)
    services: dict[str, dict] = {}
    if user.realm == "client" and company_id:
        services = await company_services(session, company_id)
        perms = apply_service_layer({p for p in role_perms if not catalog.is_bank_permission(p)}, services)
    elif user.realm == "bank":
        perms = {p for p in role_perms if catalog.service_of(p) is None or p.startswith("mapping.")}
    else:
        perms = set()
    if api_scopes is not None:
        perms = {p for p in perms if any(catalog.perm_matches(s, p) for s in api_scopes)}
    return Principal(user, user.realm, company_id, session_id, perms, role_perms, services, api_scopes=api_scopes, channel=channel)


# ---------- layer 4 ----------
UsageProvider = Callable[[AsyncSession, str, str, str, date], Awaitable[int]]
_usage_provider: UsageProvider | None = None


def register_usage_provider(fn: UsageProvider) -> None:
    global _usage_provider
    _usage_provider = fn


@dataclass
class LimitCheck:
    scope: str
    per_txn: int | None
    per_day: int | None
    per_batch: int | None
    used_today: int = 0


def evaluate_limits(checks: list[LimitCheck], amount: int, *, batch_total: int | None = None) -> Decision:
    """Pure limit evaluation. Lowest applicable limit wins; returns remaining headroom after this amount."""
    remaining: int | None = None
    for c in checks:
        if c.per_txn is not None and amount > c.per_txn:
            return Decision(False, f"Amount is over the {c.scope} per-transaction limit of {c.per_txn / 100:,.2f}.", 0, 4)
        if c.per_batch is not None and batch_total is not None and batch_total > c.per_batch:
            return Decision(False, f"Batch total is over the {c.scope} per-batch limit of {c.per_batch / 100:,.2f}.", 0, 4)
        if c.per_day is not None:
            left = c.per_day - c.used_today - amount
            if left < 0:
                return Decision(False, f"Amount would go over the {c.scope} daily limit. {max(c.per_day - c.used_today, 0) / 100:,.2f} is left today.", max(c.per_day - c.used_today, 0), 4)
            remaining = left if remaining is None else min(remaining, left)
        if c.per_txn is not None:
            left_txn = c.per_txn - amount
            remaining = left_txn if remaining is None else min(remaining, left_txn)
    return Decision(True, "Within limits.", remaining, 4)


async def limit_checks(session: AsyncSession, *, service: str, company_id: str, account_id: str | None,
                       user_id: str, on: date) -> list[LimitCheck]:
    scopes = [("company", company_id), ("user", user_id)]
    if account_id:
        scopes.append(("account", account_id))
    out = []
    for scope, sid in scopes:
        rules = (await session.execute(select(LimitRule).where(LimitRule.scope == scope, LimitRule.scope_id == sid,
                                                               LimitRule.service == service))).scalars().all()
        for r in rules:
            used = 0
            if r.per_day is not None and _usage_provider is not None:
                used = await _usage_provider(session, scope, sid, service, on)
            out.append(LimitCheck(scope, r.per_txn, r.per_day, r.per_batch, used))
    return out


# ---------- the one check function ----------
async def check(session: AsyncSession, principal: Principal, permission: str, *, company_id: str | None,
                account_id: str | None = None, amount: int | None = None, on: date | None = None,
                batch_total: int | None = None, account_flag: str | None = None) -> Decision:
    svc = catalog.service_of(permission)
    label = catalog.destination_for(permission)
    if principal.view_as and not (permission.endswith(".view") or permission == "reporting.report.run"):
        return Decision(False, "You are viewing this company read-only. Changes are not allowed.", None, 3)
    if catalog.is_bank_permission(permission) and principal.realm != "bank":
        return Decision(False, f"You do not have access to {label}.", None, 3)
    if principal.realm == "client" or principal.view_as:
        if company_id and principal.company_id and company_id != principal.company_id:
            return Decision(False, "That item belongs to another company.", None, 1)
        # layer 1
        if svc and svc not in principal.services:
            return Decision(False, f"Your company does not have the {catalog.SERVICES[svc]} service. Ask your relationship manager.", None, 1)
        # layer 2
        if svc and account_id:
            row = (await session.execute(select(CompanyAccountService).where(
                CompanyAccountService.account_id == account_id, CompanyAccountService.service_code == svc))).scalars().first()
            if row is None:
                return Decision(False, f"This account is not set up for {catalog.SERVICES[svc]}.", None, 2)
            if account_flag and not (row.flags_json or {}).get(account_flag, True):
                return Decision(False, f"This account does not allow {catalog.SERVICES[svc]} {account_flag}s.", None, 2)
    # layer 3
    if permission not in principal.permissions:
        who = "your company administrator" if principal.realm == "client" else "your bank administrator"
        return Decision(False, f"You do not have access to {label}. Ask {who}.", None, 3)
    # layer 4
    if amount is not None and svc and principal.realm == "client":
        checks = await limit_checks(session, service=svc, company_id=company_id or principal.company_id or "",
                                    account_id=account_id, user_id=principal.id, on=on or date.today())
        return evaluate_limits(checks, amount, batch_total=batch_total)
    return Decision(True, "Allowed.")


def navigation(principal: Principal) -> list[dict]:
    """Entitled navigation destinations (drives the menu)."""
    ai = get_settings().ai_enabled
    out = []
    for g in catalog.NAV:
        if g["realm"] not in ("both", principal.realm if not principal.view_as else "client"):
            continue
        items = []
        for it in g["items"]:
            realm = it.get("realm", "both")
            eff_realm = "client" if principal.view_as else principal.realm
            if realm not in ("both", eff_realm):
                continue
            if it.get("ai") and not ai:
                continue
            if it["any"] and not principal.has_any(it["any"]):
                continue
            if principal.view_as and it["key"] in ("payment-new", "payment-import", "sft-send", "approvals", "user-approvals"):
                continue
            items.append({k: it[k] for k in ("key", "label", "path")})
        if items:
            out.append({"group": g["group"], "icon": g["icon"], "items": items})
    return out


def route_permissions() -> dict[str, list[str]]:
    """path -> any-of permissions, for the frontend's route guard / 403 page."""
    out = {}
    for g in catalog.NAV:
        for it in g["items"]:
            out[it["path"]] = {"any": it["any"], "label": it["label"]}
    return out
