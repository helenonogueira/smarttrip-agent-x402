"""Shared dependencies for the SmartTrip Buyer API."""

from typing import cast

from fastapi import HTTPException, Request

from buyer.services.agent_execution import AgentExecutionService
from buyer.services.operational_repository import OperationalRepository


def get_repository(request: Request) -> OperationalRepository:
    """Return the operational repository configured for the API."""

    repository = getattr(
        request.app.state,
        "repository",
        None,
    )

    if repository is None:
        raise HTTPException(
            status_code=503,
            detail="Operational storage is unavailable.",
        )

    return cast(OperationalRepository, repository)


def get_current_user(request: Request) -> str:
    """Return the explicitly enabled local development identity."""

    if not getattr(
        request.app.state,
        "development_mode",
        False,
    ):
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
        )

    if request.client is None or request.client.host not in {
        "127.0.0.1",
        "::1",
    }:
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
        )

    return "local-development-user"


def get_execution_service(
    request: Request,
) -> AgentExecutionService:
    """Return the configured agent execution service."""

    service = getattr(
        request.app.state,
        "execution_service",
        None,
    )

    if service is None:
        raise HTTPException(
            status_code=503,
            detail="Agent execution is unavailable.",
        )

    return cast(AgentExecutionService, service)
