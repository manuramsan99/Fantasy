"""
Calendario de la jornada actual, usando `get_current_week()` (confirmado
contra una cuenta real: `{"weekNumber": 1, "openingWeekDate": "...",
"closingWeekDate": "..."}`).

Dos usos, con dos campos distintos:

  - `openingWeekDate` = cuándo abrió la ventana de la jornada EN CURSO
    (coincide con el día en que arrancaron sus primeros partidos). Se usa
    para la pausa de seguridad: el día que abre la jornada, `main.py` solo
    alinea y no toca mercado/clausulazos — vender o pujar justo cuando
    arranca es el momento de más riesgo.
  - `closingWeekDate` = cuándo cierra esa ventana (fin de la jornada en
    curso / arranque de la siguiente). Se usa para el "empujón pre-jornada":
    en los días justo antes de que cierre, si tu plantilla está floja
    conviene ser más agresivo comprando/vendiendo, porque es la última
    oportunidad antes de que la alineación quede fija para esos partidos.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional


@dataclass
class WeekSchedule:
    week_number: Optional[int]
    opening: Optional[date]
    closing: Optional[date]


def _parse_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def get_week_schedule(client) -> Optional[WeekSchedule]:
    """None si no se ha podido determinar (fallo de red, forma de respuesta
    inesperada...) — el llamador debe tratar None como "no lo sé", nunca
    asumir que es seguro operar."""
    try:
        data = client.get_current_week()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    payload = data.get("data", data)
    return WeekSchedule(
        week_number=payload.get("weekNumber"),
        opening=_parse_date(payload.get("openingWeekDate")),
        closing=_parse_date(payload.get("closingWeekDate")),
    )


def is_matchday_opening_today(client, today: Optional[date] = None) -> Optional[bool]:
    """True si hoy es la fecha en que abrió la jornada actual."""
    today = today or date.today()
    schedule = get_week_schedule(client)
    if schedule is None or schedule.opening is None:
        return None
    return schedule.opening == today


def days_until_closing(client, today: Optional[date] = None) -> Optional[int]:
    """Días que faltan para que cierre la ventana de la jornada actual (0 =
    cierra hoy, 1 = cierra mañana...). Negativo si ya cerró (no debería
    pasar mientras `isLive` sea true, pero por si acaso). None si no se ha
    podido determinar."""
    today = today or date.today()
    schedule = get_week_schedule(client)
    if schedule is None or schedule.closing is None:
        return None
    return (schedule.closing - today).days
