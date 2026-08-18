"""
Autenticación contra LaLiga Fantasy (Azure AD B2C).

LaLiga Fantasy no tiene una API pública/oficial. Este módulo reproduce el
flujo OAuth2 "Resource Owner Password Credentials" que usa la app oficial,
tal y como lo implementan proyectos open-source de la comunidad (p.ej.
Externoak/LaLigaApp en GitHub). Esto puede romperse sin aviso si LaLiga
cambia su backend de autenticación.

IMPORTANTE: usar este módulo implica iniciar sesión con tu email y
contraseña reales de LaLiga Fantasy fuera de la app/web oficial. Hazlo bajo
tu propia responsabilidad (ver README.md).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import requests

TOKEN_URL = "https://login.laliga.es/laligadspprob2c.onmicrosoft.com/oauth2/v2.0/token"
POLICY = "B2C_1A_ResourceOwnerv2"
EMAIL_CLIENT_ID = "af88bcff-1157-40a0-b579-030728aacf0b"
REDIRECT_URI = "authredirect://com.lfp.laligafantasy"

DEFAULT_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}


class AuthError(RuntimeError):
    """Fallo al autenticar contra LaLiga Fantasy."""


@dataclass
class Session:
    access_token: str
    id_token: Optional[str]
    refresh_token: Optional[str]
    expires_at: float  # epoch seconds

    @property
    def bearer_token(self) -> str:
        # La API acepta el id_token como bearer cuando no hay access_token
        # separado (ver LaLigaApp authService.js).
        return self.access_token

    def is_expired(self, safety_margin_seconds: int = 300) -> bool:
        return time.time() > (self.expires_at - safety_margin_seconds)


def login(email: str, password: str, timeout: int = 15) -> Session:
    """Inicia sesión con email/contraseña y devuelve una Session con el token."""
    params = {"p": POLICY}
    data = {
        "grant_type": "password",
        "client_id": EMAIL_CLIENT_ID,
        "scope": f"openid {EMAIL_CLIENT_ID} offline_access",
        "redirect_uri": REDIRECT_URI,
        "username": email,
        "password": password,
        "response_type": "id_token",
    }

    resp = requests.post(TOKEN_URL, params=params, data=data, headers=DEFAULT_HEADERS, timeout=timeout)

    try:
        payload = resp.json()
    except ValueError:
        payload = {}

    if not resp.ok:
        msg = payload.get("error_description") or payload.get("error") or resp.text
        raise AuthError(f"Login fallido ({resp.status_code}): {msg}")

    token = payload.get("access_token") or payload.get("id_token")
    if not token:
        raise AuthError(f"Respuesta de login sin token: {payload}")

    expires_in = payload.get("id_token_expires_in") or payload.get("expires_in") or 86400
    return Session(
        access_token=token,
        id_token=payload.get("id_token"),
        refresh_token=payload.get("refresh_token"),
        expires_at=time.time() + int(expires_in),
    )
