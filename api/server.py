from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from api.routes import webhooks_router, cases_router, health_router
from db.postgres import init_db
from utils import setup_logging, get_logger
from config import get_settings

settings = get_settings()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    logger.info("server.starting", env=settings.app_env)
    await init_db()
    logger.info("server.ready")
    yield
    logger.info("server.shutdown")


app = FastAPI(
    title="SJ Tenant Shield",
    description="Multi-agent eviction prevention system for San Jose tenants",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(webhooks_router)
app.include_router(cases_router)
