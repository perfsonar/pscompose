import uuid
from contextvars import ContextVar

from sqlalchemy.orm import scoped_session, sessionmaker

from pscompose.models import engine

# Each HTTP request gets its own SQLAlchemy session. Sessions are not thread-safe,
# and FastAPI runs sync endpoints in a thread pool, so a single shared session
# breaks under concurrent requests.
#
# Sessions are keyed on a per-request id held in a ContextVar rather than the thread id:
# FastAPI copies the request's context into whichever worker thread runs the
# endpoint, so every dependency and endpoint call in one request shares a
# session, and the middleware can close it when the request ends.
_request_id: ContextVar = ContextVar("request_id", default=None)

Session = scoped_session(sessionmaker(bind=engine), scopefunc=_request_id.get)


class SessionPerRequestMiddleware:
    """Pure ASGI middleware that gives each request its own DB session and closes it afterwards."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        token = _request_id.set(uuid.uuid4().hex)
        try:
            await self.app(scope, receive, send)
        finally:
            # Closes the session (rolling back anything uncommitted) and returns
            # its connection to the pool.
            Session.remove()
            _request_id.reset(token)
