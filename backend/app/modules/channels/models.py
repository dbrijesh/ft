"""Channel endpoints (spec 4.6, 10.1): how each company sends files to TreasuryHub."""
from __future__ import annotations

from sqlalchemy import JSON, Boolean, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity

KINDS = ("web", "desktop_agent", "sftp", "ftps", "ftp_pgp", "connect_direct", "api", "email", "fax", "sms")


class ChannelEndpoint(Entity):
    __tablename__ = "channel_endpoint"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(120), default="")
    # sftp: {"username", "home_layout": {"inbound/ach": "payments", "outbound/acks": "acks"}}
    # ftp_pgp / connect_direct: {"folder": "..."}; every kind: {"profile_id": "...", "auto_submit": bool}
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    ip_allowlist: Mapped[list] = mapped_column(JSON, default=list)
    ssh_public_key: Mapped[str] = mapped_column(Text, default="")
    customer_pgp_key: Mapped[str] = mapped_column(Text, default="")  # the customer's public key, to verify signatures
    require_pgp: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="active")
