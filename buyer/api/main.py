"""FastAPI application for the SmartTrip Buyer."""

import os
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from buyer.api.tasks import router as tasks_router
from buyer.services.operational_repository import OperationalRepository


class HealthResponse(BaseModel):
    """Public health check response."""

    status: str
    service: str
    version: str


def create_app(
    *,
    database_path: Path | None = None,
    development_mode: bool = False,
) -> FastAPI:
    """Create the SmartTrip Buyer API."""

    application = FastAPI(
        title="SmartTrip Buyer API",
        description=(
            "Task management and secure financial orchestration for SmartTrip."
        ),
        version="0.1.0",
    )

    application.state.development_mode = development_mode

    application.state.repository = (
        OperationalRepository(database_path) if database_path is not None else None
    )

    @application.get(
        "/health",
        response_model=HealthResponse,
        tags=["Health"],
    )
    def health() -> HealthResponse:
        """Return the application health status."""

        return HealthResponse(
            status="ok",
            service="smarttrip-buyer",
            version=application.version,
        )

    application.include_router(tasks_router)

    return application


def create_local_app() -> FastAPI:
    """Create an explicitly enabled local development application."""

    if os.getenv("SMARTTRIP_DEVELOPMENT_MODE") != "1":
        raise RuntimeError("Local development mode must be explicitly enabled.")

    database_path = Path(__file__).resolve().parents[1] / "data" / "operational.sqlite3"

    return create_app(
        database_path=database_path,
        development_mode=True,
    )


app = create_app()
