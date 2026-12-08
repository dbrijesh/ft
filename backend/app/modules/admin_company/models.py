from __future__ import annotations

from sqlalchemy import JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Entity


class UserChangeRequest(Entity):
    """Proposed change to an existing user (roles, overrides, limits, contact). Approved by a second admin."""
    __tablename__ = "user_change_request"
    company_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    changes_json: Mapped[dict] = mapped_column(JSON, default=dict)
    before_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending_approval")
    note: Mapped[str] = mapped_column(Text, default="")
