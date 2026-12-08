"""Request-scoped context: correlation id, actor, channel, client ip."""
from __future__ import annotations

import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class RequestContext:
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    actor_id: str | None = None
    actor_realm: str | None = None
    on_behalf_company_id: str | None = None
    channel: str = "system"  # web | api | job | system
    ip: str | None = None
    user_agent: str | None = None


_ctx: ContextVar[RequestContext | None] = ContextVar("request_ctx", default=None)


def get_ctx() -> RequestContext:
    c = _ctx.get()
    if c is None:
        c = RequestContext()
        _ctx.set(c)
    return c


def set_ctx(c: RequestContext):
    return _ctx.set(c)


def reset_ctx(token) -> None:
    _ctx.reset(token)


class job_context:
    """Context manager used by jobs so their writes are stamped channel=job."""

    def __init__(self, name: str, correlation_id: str | None = None):
        self.c = RequestContext(channel="job", actor_id=None, actor_realm="system")
        if correlation_id:
            self.c.correlation_id = correlation_id
        self.name = name
        self.token = None

    def __enter__(self):
        self.token = _ctx.set(self.c)
        return self.c

    def __exit__(self, *exc):
        _ctx.reset(self.token)
