"""FastAPI application: REST API + the MCP server mounted at /mcp."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import settings
from .db import SessionLocal, init_db
from .mcp_server import mcp as mcp_server
from .routers import auth, cart, catalog, chat, deals, eval as eval_router, orders
from .services.cart import CartError
from .services.orders import OrderError, advance_due_orders

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("twiggy.main")

mcp_app = mcp_server.streamable_http_app(streamable_http_path="/mcp")


def _seed_if_empty() -> None:
    from .models import Restaurant
    from .seed import seed_database

    db = SessionLocal()
    try:
        if db.query(Restaurant).count() == 0:
            report = seed_database(db)
            logger.info("auto-seeded dataset: %s", {k: v for k, v in report.items() if k != "csv_check"})
    finally:
        db.close()


async def _order_simulator() -> None:
    """Background lifecycle worker. Every transition is also derived lazily from
    persisted timestamps on read, so a restart never loses or repeats a step."""
    while True:
        try:
            db = SessionLocal()
            try:
                advance_due_orders(db)
            finally:
                db.close()
        except Exception:  # pragma: no cover - keep the worker alive
            logger.exception("order simulator tick failed")
        await asyncio.sleep(settings.sim_worker_interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    _seed_if_empty()
    worker = asyncio.create_task(_order_simulator())
    try:
        async with mcp_app.router.lifespan_context(mcp_app):
            logger.info("Twiggy Genie backend ready (LLM mode: %s)", "live" if settings.llm_enabled else "deterministic")
            yield
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker


app = FastAPI(
    title="Twiggy Genie API",
    version=settings.version,
    description=(
        "Twiggy commerce backend + Genie agent + an authenticated remote MCP server (Streamable HTTP at /mcp)."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins) + ["*"] if "*" in settings.cors_origins else list(settings.cors_origins),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


@app.exception_handler(CartError)
async def cart_error_handler(_request: Request, exc: CartError):
    return JSONResponse(status_code=409, content={"error": exc.code, "message": exc.message, "details": exc.details})


@app.exception_handler(OrderError)
async def order_error_handler(_request: Request, exc: OrderError):
    status = 409 if exc.code not in ("forbidden",) else 403
    if exc.code in ("invalid_confirmation",):
        status = 422
    return JSONResponse(status_code=status, content={"error": exc.code, "message": exc.message, "details": exc.details})


@app.exception_handler(LookupError)
async def lookup_handler(_request: Request, exc: LookupError):
    return JSONResponse(status_code=404, content={"error": "not_found", "message": str(exc)})


@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": settings.version,
        "llm_mode": "live" if settings.llm_enabled else "deterministic",
        "mcp_endpoint": "/mcp",
    }


@app.get("/")
def root():
    return {
        "name": "Twiggy Genie",
        "docs": "/docs",
        "health": "/health",
        "mcp": "/mcp",
        "eval_token": "POST /api/eval/token",
    }


app.include_router(auth.router)
app.include_router(eval_router.router)
app.include_router(catalog.router)
app.include_router(cart.router)
app.include_router(orders.router)
app.include_router(deals.router)
app.include_router(chat.router)

# The MCP server: Streamable HTTP transport at exactly /mcp, authenticated per user by
# bearer token. Mounted last at "/" so every REST route declared above matches first.
app.mount("/", mcp_app)
