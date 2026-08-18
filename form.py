"""
"Forma reciente" de un jugador, calculada solo con datos de la API oficial
(sin scraping de terceros): el histórico de puntos por jornada que devuelve
`get_player_details()` (`playerMaster.playerStats`, lista de
{weekNumber, totalPoints, ...}).

Por qué esto importa: los `points` que trae la plantilla/mercado son el
acumulado de temporada, que no dice nada de cómo está rindiendo el jugador
AHORA. Comparando la media reciente con la media de temporada se obtiene una
señal razonable de:
  - jugador "en racha" (recent_avg > season_avg): buen candidato a fichar
    antes de que su precio suba, o a mantener en el once.
  - jugador "de capa caída" (recent_avg < season_avg): candidato a vender
    antes de que su precio baje, aunque su acumulado de temporada siga
    pareciendo bueno.

No sustituye a los datos de valor de mercado en sí (subidas/bajadas reales
de precio), que la API oficial no expone; es una aproximación basada solo en
rendimiento, que es lo único disponible sin depender de una web externa.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class PlayerForm:
    season_avg: float
    recent_avg: float
    jornadas_played: int
    recent_jornadas: int

    @property
    def trend_ratio(self) -> float:
        """>1 = rindiendo mejor últimamente que su media de temporada.
        <1 = rindiendo peor (señal de venta / precio inflado)."""
        if self.season_avg <= 0:
            return 1.0
        return self.recent_avg / self.season_avg

    def blended_score(self, recent_weight: float) -> float:
        """Mezcla season_avg y recent_avg. recent_weight=0 -> puro season_avg
        (comportamiento equivalente a ignorar la forma reciente);
        recent_weight=1 -> puro recent_avg."""
        recent_weight = max(0.0, min(1.0, recent_weight))
        return self.season_avg * (1 - recent_weight) + self.recent_avg * recent_weight


def compute_player_form(player_stats: list[dict], last_n: int = 5) -> Optional[PlayerForm]:
    played = [s for s in (player_stats or []) if s.get("totalPoints") is not None]
    if not played:
        return None
    played.sort(key=lambda s: s.get("weekNumber", 0))
    season_avg = sum(s["totalPoints"] for s in played) / len(played)
    recent = played[-last_n:]
    recent_avg = sum(s["totalPoints"] for s in recent) / len(recent)
    return PlayerForm(
        season_avg=season_avg,
        recent_avg=recent_avg,
        jornadas_played=len(played),
        recent_jornadas=len(recent),
    )


def fetch_player_forms(client, league_id: str, player_ids: set[str], last_n: int = 5) -> dict[str, PlayerForm]:
    """Llama a get_player_details() una vez por cada id en `player_ids` (el id
    GLOBAL del jugador, no el playerTeamId de tu plantilla) y devuelve un
    dict player_id -> PlayerForm. Tolerante a fallos: si una llamada
    individual falla, ese jugador simplemente no tendrá forma calculada (se
    hace fallback a los puntos de temporada allá donde se use).

    Hace tantas peticiones como jugadores en `player_ids`: úsalo solo cuando
    de verdad esté activado en config (no en cada dry-run/dump por defecto).
    """
    forms: dict[str, PlayerForm] = {}
    for player_id in player_ids:
        if not player_id:
            continue
        try:
            details = client.get_player_details(player_id, league_id)
        except Exception:
            # Best-effort: un fallo puntual (timeout, 404 de un jugador
            # concreto, respuesta rara...) no debe tumbar la ejecución
            # entera por una mejora opcional. Ese jugador se queda sin
            # forma calculada y cae al fallback de puntos de temporada.
            continue
        if not isinstance(details, dict):
            continue
        player_master = details.get("playerMaster") or details
        stats = player_master.get("playerStats") or []
        form = compute_player_form(stats, last_n=last_n)
        if form:
            forms[str(player_id)] = form
    return forms
