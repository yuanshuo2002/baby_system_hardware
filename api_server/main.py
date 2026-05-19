from __future__ import annotations

import argparse
import time

from aiohttp import web

from .config import ApiServerConfig
from .database import Database
from .responses import fail
from .routes import register_routes


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except RuntimeError as exc:
        message = str(exc)
        status = 503 if "database_not_configured" in message or "driver" in message else 500
        return fail(50001, message, status=status)
    except ValueError as exc:
        return fail(40010, str(exc), status=400)
    except Exception as exc:
        return fail(50000, f"internal_error: {exc}", status=500)


def create_app(config: ApiServerConfig | None = None) -> web.Application:
    config = config or ApiServerConfig.from_env()
    app = web.Application(middlewares=[error_middleware])
    app["config"] = config
    app["db"] = Database(config.database_url)
    app["started_at"] = time.time()
    register_routes(app)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Baby Agent backend API server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    web.run_app(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
