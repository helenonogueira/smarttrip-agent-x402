from dataclasses import dataclass

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWTError


class AuthenticationError(Exception):
    """Raised when an access token cannot be authenticated."""


@dataclass(frozen=True)
class CognitoSettings:
    region: str
    user_pool_id: str
    client_id: str

    @property
    def issuer(self) -> str:
        return f"https://cognito-idp.{self.region}.amazonaws.com/{self.user_pool_id}"


class CognitoAuthenticator:
    """Validate Cognito access tokens and resolve user identity."""

    def __init__(self, settings: CognitoSettings) -> None:
        self.settings = settings
        self.jwks_client = PyJWKClient(
            f"{settings.issuer}/.well-known/jwks.json",
            cache_jwk_set=True,
            lifespan=300,
            timeout=5,
        )

    def authenticate(self, token: str) -> str:
        try:
            signing_key = self.jwks_client.get_signing_key_from_jwt(token)

            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                issuer=self.settings.issuer,
                options={
                    "verify_aud": False,
                    "require": [
                        "exp",
                        "iat",
                        "iss",
                        "sub",
                        "token_use",
                        "client_id",
                    ],
                },
            )
        except PyJWTError as exc:
            raise AuthenticationError("Invalid or expired access token") from exc

        if claims.get("token_use") != "access":
            raise AuthenticationError("Invalid token type")

        if claims.get("client_id") != self.settings.client_id:
            raise AuthenticationError("Invalid token client")

        subject = claims.get("sub")

        if not isinstance(subject, str) or not subject.strip():
            raise AuthenticationError("Invalid user identity")

        return subject
