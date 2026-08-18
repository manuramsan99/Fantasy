"""
Detección de "hoy es el día en que arranca la jornada actual", usando
`get_current_week()` (campo `openingWeekDate`, confirmado contra una cuenta
real: `{"weekNumber": 1, "openingWeekDate": "...", "closingWeekDate": "..."}`).

Se usa como freno de seguridad para un bot que corre todos los días: el día
que abre la jornada, `main.py` solo alinea y no toca mercado/clausulazos —
vender o pujar justo cuando la jornada arranca es el momento de más riesgo
(jugadores a punto de puntuar, cambios de última hora). Al día siguiente
vuelve a operar con normalidad.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional


def _parse_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def is_matchday_opening_today(client, today: Optional[date] = None) -> Optional[bool]:
    """True si hoy es la fecha de `openingWeekDate` de la jornada actual,
    False si no. None si no se ha podido determinar (fallo de red, forma de
    respuesta inesperada...) — el llamador debe tratar None como "no lo sé",
    nunca asumir que es seguro operar."""
    today = today or date.today()
    try:
        data = client.get_current_week()
    except Exception:
        return None

    if not isinstance(data, dict):
        return None
    payload = data.get("data", data)
    opening = _parse_date(payload.get("openingWeekDate"))
    if opening is None:
        return None
    return opening == today
