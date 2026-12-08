"""Permission catalogue, services, roles and navigation destinations.

Permissions are `<service>.<resource>.<action>`. When the first segment is a bank *service* code
(listed in SERVICES) the company must hold that service (entitlement layer 1). Other prefixes
(admin, payments, settings, bank, ops, config, account) are not service-bound.
"""
from __future__ import annotations

SERVICES: dict[str, str] = {
    "reporting": "Account information and reporting",
    "ach": "ACH origination",
    "wire": "Wire transfer",
    "instant": "Instant payments",
    "book": "Book transfer",
    "check": "Check print",
    "card": "Card payments",
    "sft": "Secure file transfer",
    "mapping": "File mapping",
    "positivepay": "Positive pay",
    "ip": "Integrated payables",
}

PAYMENT_TYPES = {
    "ach": "ach", "wire_domestic": "wire", "wire_intl": "wire", "instant": "instant",
    "book": "book", "check": "check", "card": "card",
}
PAYMENT_TYPE_LABELS = {
    "ach": "ACH", "wire_domestic": "Domestic wire", "wire_intl": "International wire",
    "instant": "Instant payment", "book": "Book transfer", "check": "Check print", "card": "Card payment",
}

PERMISSIONS: dict[str, str] = {
    # reporting
    "reporting.balance.view": "View balances",
    "reporting.transaction.view": "View transactions",
    "reporting.report.run": "Run reports",
    "reporting.report.manage": "Save and share report definitions",
    "reporting.schedule.manage": "Schedule report delivery",
    "reporting.group.manage": "Manage account groups",
    # payments per type
    **{f"{s}.payment.{a}": f"{lbl}: {a} payments" for s, lbl in
       [("ach", "ACH"), ("wire", "Wire"), ("instant", "Instant"), ("book", "Book transfer"), ("check", "Check print"), ("card", "Card")]
       for a in ("view", "create", "approve")},
    "ach.template.manage": "Manage ACH templates",
    "wire.template.manage": "Manage wire templates",
    "wire.payment.recall": "Request wire recalls",
    "payments.template.view": "View templates",
    "payments.template.approve": "Approve templates",
    "payments.beneficiary.view": "View beneficiaries",
    "payments.beneficiary.manage": "Manage beneficiaries",
    "payments.companymap.manage": "Manage company maps",
    "ip.file.upload": "Send payment files",
    "ip.file.approve": "Approve payment files",
    "ip.file.view": "View payment files and their journey",
    "ip.ack.view": "View acknowledgements",
    "ip.ack.manage": "Choose how acknowledgements are delivered",
    "settings.sdk.manage": "Manage SDK and agent installations",
    # sft & mapping
    "sft.file.send": "Send files",
    "sft.file.receive": "Receive and download files",
    "sft.file.view": "View file transfers",
    "mapping.profile.view": "View mapping profiles",
    "mapping.profile.edit": "Edit mapping profiles",
    "mapping.profile.publish": "Publish mapping profiles",
    "mapping.profile.run": "Run mapping profiles",
    "mapping.lookup.manage": "Manage lookup tables",
    # positive pay
    "positivepay.issue.manage": "Manage check issues",
    "positivepay.exception.view": "View positive pay exceptions",
    "positivepay.exception.decide": "Decide positive pay exceptions",
    # client administration
    "admin.company.view": "View company profile",
    "admin.company.edit": "Edit company contacts",
    "admin.user.view": "View users",
    "admin.user.create": "Create users",
    "admin.user.edit": "Edit users",
    "admin.user.approve": "Approve user changes",
    "admin.role.manage": "Manage roles",
    "admin.limit.manage": "Manage limits",
    "account.number.reveal": "Reveal full account numbers",
    "settings.api.manage": "Manage API clients",
    # bank
    "bank.company.view": "View companies",
    "bank.company.onboard": "Onboard companies",
    "bank.company.edit": "Edit companies",
    "bank.company.approve": "Approve company onboarding and changes",
    "bank.user.view": "View users across companies",
    "bank.user.manage": "Lock and unlock users",
    "bank.viewas": "View as a client company",
    "bank.message.send": "Send bank announcements",
    "ops.audit.view": "Search the audit log",
    "ops.audit.export": "Export audit events",
    "ops.fileload.view": "View file load events",
    "ops.fileload.reprocess": "Reprocess and cancel file runs",
    "ops.fileload.upload": "Upload inbound bank files",
    "ops.jobs.view": "View scheduled events",
    "ops.jobs.run": "Run and pause scheduled jobs",
    "ops.token.manage": "Manage MFA devices",
    "ops.undeliverable.manage": "Maintain undeliverable addresses",
    "ops.message.view": "View the message monitor",
    "ops.message.replay": "Replay backed-out messages",
    "ops.transport.view": "View the transport monitor",
    "ops.transport.test": "Send transport tests",
    "ops.outbound.reprocess": "Resend and reprocess outbound files",
    "ops.wire.eod": "Work the wire end-of-day board",
    "ops.ack.manage": "Link and dismiss unmatched acknowledgements",
    "transition.view": "View migrations",
    "transition.manage": "Run migrations, shadow runs and parity rules",
    "transition.cutover": "Request cutover and rollback",
    "transition.cutover.approve": "Approve cutover and rollback",
    "config.view": "View bank configuration",
    "config.change": "Propose bank configuration changes",
    "config.change.approve": "Approve bank configuration changes",
}

_ALL_PAY_VIEW = [f"{s}.payment.view" for s in ("ach", "wire", "instant", "book", "check", "card")]
_ALL_PAY_CREATE = [f"{s}.payment.create" for s in ("ach", "wire", "instant", "book", "check", "card")]
_ALL_PAY_APPROVE = [f"{s}.payment.approve" for s in ("ach", "wire", "instant", "book", "check", "card")]

CLIENT_ROLES: dict[str, dict] = {
    "client_admin": {"name": "Company administrator", "perms": [
        "admin.*", "account.number.reveal", "settings.api.manage", "settings.sdk.manage", "ip.ack.*", "ip.file.view",
        "reporting.balance.view", "payments.template.view",
        "payments.beneficiary.view", "sft.file.view", "mapping.profile.view"]},
    "payment_maker": {"name": "Payment maker", "perms": [
        *_ALL_PAY_VIEW, *_ALL_PAY_CREATE, "ach.template.manage", "wire.template.manage", "wire.payment.recall",
        "payments.template.view", "payments.beneficiary.view", "payments.beneficiary.manage",
        "payments.companymap.manage", "ip.file.upload", "ip.file.view", "ip.ack.view", "reporting.balance.view",
        "positivepay.issue.manage", "positivepay.exception.view", "mapping.profile.view", "mapping.profile.run"]},
    "payment_approver": {"name": "Payment approver", "perms": [
        *_ALL_PAY_VIEW, *_ALL_PAY_APPROVE, "payments.template.view", "payments.template.approve",
        "ip.file.approve", "ip.file.view", "ip.ack.view", "payments.beneficiary.view", "reporting.balance.view",
        "positivepay.exception.view", "positivepay.exception.decide", "mapping.profile.publish", "mapping.profile.view"]},
    "reporting_user": {"name": "Reporting user", "perms": [
        "reporting.*", "positivepay.exception.view"]},
    "file_transfer_user": {"name": "File transfer user", "perms": [
        "sft.*", "mapping.profile.view", "mapping.profile.edit", "mapping.profile.run", "mapping.lookup.manage",
        "ip.file.upload", "ip.file.view", "positivepay.issue.manage"]},
    "client_it_integrator": {"name": "Client IT integrator", "perms": [
        "settings.api.manage", "settings.sdk.manage", "ip.file.upload", "ip.file.view", "ip.ack.*", "sft.*",
        "mapping.profile.view", "mapping.profile.edit", "mapping.profile.run"]},
}

BANK_ROLES: dict[str, dict] = {
    "relationship_manager": {"name": "Relationship manager", "perms": [
        "bank.company.*", "bank.user.view", "bank.viewas", "bank.message.send", "config.view", "ops.audit.view"]},
    "ops_analyst": {"name": "Bank operations analyst", "perms": [
        "ops.fileload.*", "ops.jobs.*", "ops.audit.view", "bank.company.view", "bank.viewas", "config.view",
        "mapping.profile.view", "mapping.profile.run", "ops.message.*", "ops.transport.*", "ops.outbound.*", "ops.wire.*", "ops.ack.*",
        "transition.view"]},
    "implementation_specialist": {"name": "Implementation specialist", "perms": [
        "transition.view", "transition.manage", "transition.cutover", "mapping.profile.*", "mapping.lookup.manage", "config.view",
        "ops.message.view", "ops.transport.*", "ops.fileload.view", "bank.company.view", "bank.viewas", "ops.audit.view"]},
    "bank_admin": {"name": "Bank administrator", "perms": [
        "config.*", "bank.company.view", "bank.message.send", "ops.jobs.view", "mapping.profile.*",
        "mapping.lookup.manage", "ops.audit.view", "ops.transport.*", "transition.view", "transition.cutover.approve"]},
    "security_officer": {"name": "Bank security officer", "perms": [
        "ops.token.manage", "ops.undeliverable.manage", "bank.user.*", "ops.audit.*", "bank.company.view"]},
    "auditor": {"name": "Auditor", "perms": [
        "ops.audit.view", "ops.audit.export", "ops.fileload.view", "ops.jobs.view", "config.view",
        "bank.company.view", "bank.user.view", "mapping.profile.view"]},
}

# Approval action types -> permission needed to approve
APPROVE_PERMISSION = {
    **{f"payment.{t}": f"{svc}.payment.approve" for t, svc in PAYMENT_TYPES.items()},
    "payment.import": "ip.file.approve",
    "template.change": "payments.template.approve",
    "user.create": "admin.user.approve",
    "user.change": "admin.user.approve",
    "company.onboard": "bank.company.approve",
    "bank.config.change": "config.change.approve",
    "mapping.publish": "mapping.profile.publish",
    "mapping.publish.bank": "mapping.profile.publish",
    "transition.cutover": "transition.cutover.approve",
    "transition.rollback": "transition.cutover.approve",
}
ACTION_LABELS = {
    **{f"payment.{t}": f"{lbl} payment" for t, lbl in PAYMENT_TYPE_LABELS.items()},
    "payment.import": "Payment import",
    "template.change": "Payment template",
    "user.create": "New user",
    "user.change": "User change",
    "company.onboard": "Company onboarding",
    "bank.config.change": "Bank configuration change",
    "mapping.publish": "Mapping profile publish",
    "mapping.publish.bank": "Bank-wide mapping profile publish",
    "transition.cutover": "Cutover to TreasuryHub",
    "transition.rollback": "Rollback to the legacy platform",
}

# Navigation: groups -> destinations. `any` = any of these permissions grants the item.
NAV: list[dict] = [
    {"group": "Dashboard", "icon": "layout-dashboard", "realm": "both", "items": [
        {"key": "history", "label": "My history", "path": "/history", "any": []},
        {"key": "dashboard", "label": "Dashboard", "path": "/dashboard", "any": []},
        {"key": "guides", "label": "Guides", "path": "/guides", "any": []},
        {"key": "assistant", "label": "Treasury assistant", "path": "/assistant", "any": [
            "reporting.balance.view", "reporting.transaction.view", "ip.file.view", "ip.ack.view", *_ALL_PAY_VIEW, "ops.fileload.view", "transition.view"]},
        {"key": "approvals", "label": "Approvals", "path": "/approvals", "any": [
            *_ALL_PAY_APPROVE, "payments.template.approve", "ip.file.approve", "admin.user.approve",
            "mapping.profile.publish", "bank.company.approve", "config.change.approve", "transition.cutover.approve"]},
    ]},
    {"group": "Account Information", "icon": "landmark", "realm": "client", "items": [
        {"key": "balances", "label": "Balances", "path": "/reporting/balances", "any": ["reporting.balance.view"]},
        {"key": "transactions", "label": "Transactions", "path": "/reporting/transactions", "any": ["reporting.transaction.view"]},
        {"key": "reports", "label": "Standard reports", "path": "/reporting/reports", "any": ["reporting.report.run"]},
        {"key": "report-builder", "label": "Report builder", "path": "/reporting/builder", "any": ["reporting.report.manage"]},
        {"key": "saved-reports", "label": "Saved and scheduled reports", "path": "/reporting/saved", "any": ["reporting.report.run"]},
        {"key": "groups", "label": "Account groups", "path": "/reporting/groups", "any": ["reporting.group.manage"]},
        {"key": "ask", "label": "Ask your accounts", "path": "/reporting/ask", "any": ["reporting.report.run"], "ai": True},
    ]},
    {"group": "Payments & Transfers", "icon": "banknote", "realm": "client", "items": [
        {"key": "payments", "label": "Payment activity", "path": "/payments", "any": _ALL_PAY_VIEW},
        {"key": "payment-new", "label": "Create payment", "path": "/payments/new", "any": _ALL_PAY_CREATE},
        {"key": "payment-import", "label": "Send a payment file", "path": "/payments/imports", "any": ["ip.file.upload"]},
        {"key": "payment-files", "label": "Payment files", "path": "/payables/files", "any": ["ip.file.view"]},
        {"key": "acks", "label": "Acknowledgements", "path": "/payables/acks", "any": ["ip.ack.view"]},
        {"key": "switch", "label": "Easy switch", "path": "/switch", "any": ["ip.file.view", "admin.company.view"]},
        {"key": "moving", "label": "Moving to TreasuryHub", "path": "/moving", "any": ["ip.file.view", "admin.company.view"]},
        {"key": "templates", "label": "Templates", "path": "/payments/templates", "any": ["payments.template.view"]},
        {"key": "beneficiaries", "label": "Beneficiaries", "path": "/payments/beneficiaries", "any": ["payments.beneficiary.view"]},
        {"key": "company-maps", "label": "Company maps", "path": "/payments/company-maps", "any": ["payments.companymap.manage"]},
        {"key": "pp-issues", "label": "Positive pay issues", "path": "/positive-pay/issues", "any": ["positivepay.issue.manage"]},
        {"key": "pp-exceptions", "label": "Positive pay exceptions", "path": "/positive-pay/exceptions", "any": ["positivepay.exception.view"]},
    ]},
    {"group": "Secure File Transfer", "icon": "folder-sync", "realm": "both", "items": [
        {"key": "sft-send", "label": "Send files", "path": "/sft/send", "any": ["sft.file.send"], "realm": "client"},
        {"key": "sft-received", "label": "Received files", "path": "/sft/received", "any": ["sft.file.receive"], "realm": "client"},
        {"key": "sft-transfers", "label": "Transfer history", "path": "/sft/transfers", "any": ["sft.file.view", "sft.file.send"], "realm": "client"},
        {"key": "mapping-profiles", "label": "Mapping profiles", "path": "/mapping/profiles", "any": ["mapping.profile.view"]},
        {"key": "lookup-tables", "label": "Lookup tables", "path": "/mapping/lookups", "any": ["mapping.lookup.manage"]},
    ]},
    {"group": "Administration", "icon": "users", "realm": "both", "items": [
        {"key": "users", "label": "Users", "path": "/admin/users", "any": ["admin.user.view"], "realm": "client"},
        {"key": "user-approvals", "label": "User approvals", "path": "/admin/user-approvals", "any": ["admin.user.approve"], "realm": "client"},
        {"key": "roles", "label": "Roles", "path": "/admin/roles", "any": ["admin.role.manage"], "realm": "client"},
        {"key": "limits", "label": "Limits", "path": "/admin/limits", "any": ["admin.limit.manage"], "realm": "client"},
        {"key": "company-profile", "label": "Company profile", "path": "/admin/company", "any": ["admin.company.view"], "realm": "client"},
        {"key": "companies", "label": "Companies", "path": "/companies", "any": ["bank.company.view"], "realm": "bank"},
        {"key": "onboard", "label": "Onboard a company", "path": "/companies/onboard", "any": ["bank.company.onboard"], "realm": "bank"},
        {"key": "bank-users", "label": "User lookup", "path": "/bank-users", "any": ["bank.user.view"], "realm": "bank"},
        {"key": "announcements", "label": "Announcements", "path": "/announcements", "any": ["bank.message.send"], "realm": "bank"},
    ]},
    {"group": "My Settings", "icon": "user-cog", "realm": "both", "items": [
        {"key": "profile", "label": "My profile", "path": "/settings/profile", "any": []},
        {"key": "subscriptions", "label": "Alert subscriptions", "path": "/settings/subscriptions", "any": []},
        {"key": "vault", "label": "File vault", "path": "/settings/vault", "any": []},
        {"key": "api-clients", "label": "API clients and devices", "path": "/settings/devices", "any": []},
    ]},
    {"group": "System", "icon": "server-cog", "realm": "bank", "items": [
        {"key": "audit", "label": "Audit service", "path": "/ops/audit", "any": ["ops.audit.view"]},
        {"key": "channel-audit", "label": "Channel audit", "path": "/ops/channel-audit", "any": ["ops.audit.view"]},
        {"key": "file-loads", "label": "File load events", "path": "/ops/file-loads", "any": ["ops.fileload.view"]},
        {"key": "outbound", "label": "Outbound files", "path": "/ops/outbound", "any": ["ops.fileload.view"]},
        {"key": "messages", "label": "Message monitor", "path": "/ops/messages", "any": ["ops.message.view"]},
        {"key": "transports", "label": "Transport monitor", "path": "/ops/transports", "any": ["ops.transport.view"]},
        {"key": "wire-eod", "label": "Wire end of day", "path": "/ops/wire-eod", "any": ["ops.wire.eod"]},
        {"key": "unmatched-acks", "label": "Unmatched acknowledgements", "path": "/ops/unmatched-acks", "any": ["ops.ack.manage"]},
        {"key": "migrations", "label": "Migration cockpit", "path": "/transition", "any": ["transition.view"]},
        {"key": "jobs", "label": "Scheduled events", "path": "/ops/jobs", "any": ["ops.jobs.view"]},
        {"key": "tokens", "label": "Token administration", "path": "/ops/tokens", "any": ["ops.token.manage"]},
        {"key": "undeliverable", "label": "Undeliverable list", "path": "/ops/undeliverable", "any": ["ops.undeliverable.manage"]},
        {"key": "ops-upload", "label": "File upload", "path": "/ops/upload", "any": ["ops.fileload.upload"]},
        {"key": "config", "label": "Bank configuration", "path": "/config", "any": ["config.view"]},
        {"key": "routing", "label": "Payables routing", "path": "/config/routing", "any": ["config.view"]},
    ]},
]


def perm_matches(granted: str, wanted: str) -> bool:
    if granted == wanted or granted == "*":
        return True
    if granted.endswith(".*"):
        return wanted.startswith(granted[:-1])
    return False


def expand(patterns: list[str] | set[str], catalog: dict[str, str] | None = None) -> set[str]:
    catalog = catalog or PERMISSIONS
    out: set[str] = set()
    for p in patterns:
        if "*" in p:
            out |= {k for k in catalog if perm_matches(p, k)}
        else:
            out.add(p)
    return out


def service_of(permission: str) -> str | None:
    head = permission.split(".", 1)[0]
    return head if head in SERVICES else None


def is_bank_permission(permission: str) -> bool:
    return permission.split(".", 1)[0] in ("bank", "ops", "config", "transition")


def describe(permission: str) -> str:
    return PERMISSIONS.get(permission, permission)


def destination_for(permission: str) -> str:
    for g in NAV:
        for it in g["items"]:
            if permission in it["any"]:
                return it["label"]
    return describe(permission)
