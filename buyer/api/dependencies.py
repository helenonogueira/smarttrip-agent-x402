from fastapi import HTTPException, Request, status

from buyer.api.auth import AuthenticationError, CognitoAuthenticator
from buyer.services.agent_execution import AgentExecutionService
from buyer.services.repository_protocol import OperationalRepositoryProtocol


def get_repository(request: Request) -> OperationalRepositoryProtocol:
    repository = getattr(request.app.state, "repository", None)

    if not isinstance(repository, OperationalRepositoryProtocol):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Repository unavailable",
        )

    return repository


def get_current_user(request: Request) -> str:
    authenticator = getattr(
        request.app.state,
        "authenticator",
        None,
    )

    authorization = request.headers.get("Authorization")

    if authorization is not None:
        scheme, _, token = authorization.partition(" ")

        if (
            scheme.lower() != "bearer"
            or not token.strip()
            or not isinstance(authenticator, CognitoAuthenticator)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

        try:
            return authenticator.authenticate(token.strip())
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired access token",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

    if (
        authenticator is None
        and getattr(request.app.state, "development_mode", False)
        and request.client is not None
        and request.client.host in {"127.0.0.1", "::1"}
    ):
        return "local-development-user"

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_execution_service(request: Request) -> AgentExecutionService:
    service = getattr(
        request.app.state,
        "execution_service",
        None,
    )

    if not isinstance(service, AgentExecutionService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Execution service unavailable",
        )

    return service
