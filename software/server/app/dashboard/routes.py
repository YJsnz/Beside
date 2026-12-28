"""Application dashboard endpoint."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import DashboardUnauthorized, dashboard, parent_timeline
from .categories import category_comparison
from .weekly import weekly_report
from .history import reading_history

router = APIRouter()


@router.get("/v1/children/{child_id}/reading-history")
async def get_reading_history(child_id: str, request: Request):
    headers = {"Cache-Control": "no-store"}
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    query = request.query_params.multi_items()
    params = dict(query)
    if len(params) != len(query) or not {"from", "to"} <= set(params) or set(params) - {"from", "to", "source", "before"}:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    def load():
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            return reading_history(conn, parts[1], child_id, params["from"], params["to"],
                                   params.get("source", "all"), params.get("before"))
    try:
        result = await run_in_threadpool(load)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except PermissionError:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


@router.get("/v1/children/{child_id}/weekly-report")
async def get_weekly_report(child_id: str, request: Request):
    headers = {"Cache-Control": "no-store"}
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    query = request.query_params.multi_items()
    params = dict(query)
    if len(params) != len(query) or set(params) not in ({"week"}, {"week", "before"}):
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    def load():
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            return weekly_report(conn, parts[1], child_id, params["week"], before=params.get("before"))
    try:
        result = await run_in_threadpool(load)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except PermissionError:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


@router.get("/v1/children/{child_id}/category-comparison")
async def get_category_comparison(child_id: str, request: Request):
    headers = {"Cache-Control": "no-store"}
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    query = request.query_params.multi_items()
    if len(query) != 1 or query[0][0] != "week":
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    def load():
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            return category_comparison(conn, parts[1], child_id, query[0][1])
    try:
        result = await run_in_threadpool(load)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except PermissionError:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


def load_dashboard(application, token):
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("database unavailable")
    with psycopg.connect(url, autocommit=True, connect_timeout=2) as conn:
        return dashboard(conn, application, token)


@router.get("/v1/app/{application}/dashboard")
async def get_dashboard(application: str, request: Request):
    headers = {"Cache-Control": "no-store"}
    parts = request.headers.get("authorization", "").split()
    if application not in ("parent", "teacher") or len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    try:
        result = await run_in_threadpool(load_dashboard, application, parts[1])
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


def load_timeline(token, child_id, before):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return parent_timeline(conn, token, child_id, before)


@router.get("/v1/children/{child_id}/timeline")
async def get_timeline(child_id: str, request: Request):
    headers = {"Cache-Control": "no-store"}
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    query = request.query_params.multi_items()
    if len(query) > 1 or any(key != "before" for key, _ in query):
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    try:
        result = await run_in_threadpool(load_timeline, parts[1], child_id, query[0][1] if query else None)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except PermissionError:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)
