"""
Cliente HTTP para la API (no oficial) de LaLiga Fantasy.

Endpoints reconstruidos a partir del proyecto open-source Externoak/LaLigaApp
(temporada 26/27). Pueden cambiar sin previo aviso; si algo empieza a fallar
con 404/400, lo primero es revisar si LaLiga ha modificado las rutas.
"""
from __future__ import annotations

from typing import Any, Optional

import requests

from auth import Session

API_BASE_URL = "https://fantasy-api.llt-services.com/api"
COMPETITION_ID = "1"  # 1 = LaLiga
CMP = f"/v1/competition/{COMPETITION_ID}"


class ApiError(RuntimeError):
    pass


class FantasyClient:
    def __init__(self, session: Session, timeout: int = 15):
        self.session = session
        self.timeout = timeout
        self.http = requests.Session()

    # -- infra -------------------------------------------------------
    def _headers(self) -> dict:
        return {
            "Content-Type": "application/json",
            "x-lang": "es",
            "Authorization": f"Bearer {self.session.bearer_token}",
        }

    def _request(self, method: str, path: str, **kwargs) -> Any:
        url = f"{API_BASE_URL}{path}"
        headers = self._headers()
        # Igual que hace la app oficial: en peticiones sin body no mandamos
        # Content-Type, si no la API responde 400 en algunos endpoints.
        if "json" not in kwargs:
            headers.pop("Content-Type", None)
        resp = self.http.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            data = resp.json()
        except ValueError:
            data = resp.text
        if not resp.ok:
            raise ApiError(f"{method} {path} -> {resp.status_code}: {data}")
        return data

    def get(self, path: str, **kwargs) -> Any:
        return self._request("GET", path, **kwargs)

    def post(self, path: str, json: Optional[dict] = None, **kwargs) -> Any:
        return self._request("POST", path, json=json, **kwargs)

    def put(self, path: str, json: Optional[dict] = None, **kwargs) -> Any:
        return self._request("PUT", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs) -> Any:
        return self._request("DELETE", path, **kwargs)

    # -- usuario / ligas ----------------------------------------------
    def get_current_user(self) -> dict:
        return self.get("/v4/user/me?x-lang=es")

    def get_leagues(self) -> list:
        data = self.get(f"{CMP}/leagues?x-lang=es")
        if isinstance(data, dict):
            return data.get("elements") or data.get("leagues") or []
        return data or []

    def get_league_ranking(self, league_id: str) -> list:
        data = self.get(f"{CMP}/leagues/{league_id}/standing?x-lang=es")
        if isinstance(data, dict):
            return data.get("elements") or []
        return data or []

    # -- jornadas / calendario --------------------------------------------
    def get_current_week(self) -> Any:
        return self.get(f"{CMP}/week/current?x-lang=es")

    def get_matchday(self, week_number: int) -> Any:
        """Calendario de partidos de una jornada (fechas de cada partido).
        Se usa para saber si HOY es el día en que arranca la jornada
        (`schedule.is_matchday_start`), antes de decidir si el bot puede
        vender/pujar hoy."""
        return self.get(f"{CMP}/calendar?weekNumber={week_number}&x-lang=es")

    # -- equipo / alineación --------------------------------------------
    def get_team_data(self, league_id: str, team_id: str) -> dict:
        return self.get(f"{CMP}/leagues/{league_id}/teams/{team_id}?x-lang=es")

    def get_current_lineup(self, team_id: str) -> dict:
        return self.get(f"{CMP}/teams/{team_id}/lineup?x-lang=es")

    def update_lineup(self, team_id: str, lineup_data: dict) -> Any:
        return self.put(f"{CMP}/teams/{team_id}/lineup?x-lang=es", json=lineup_data)

    def get_free_formations(self) -> Any:
        return self.get("/v4/teams/lineup/formations?option=free&x-lang=es")

    def get_team_money(self, team_id: str) -> dict:
        return self.get(f"{CMP}/teams/{team_id}/money?x-lang=es")

    # -- jugadores / mercado --------------------------------------------
    def get_all_players(self) -> list:
        data = self.get(f"{CMP}/players?x-lang=es")
        if isinstance(data, dict):
            return data.get("elements") or []
        return data or []

    def get_market(self, league_id: str) -> Any:
        return self.get(f"{CMP}/league/{league_id}/market?x-lang=es")

    def get_player_details(self, player_id: str, league_id: str) -> dict:
        """Detalle de un jugador dentro de tu liga: incluye
        `playerMaster.playerStats`, el histórico de puntos por jornada que
        usa `form.py` para calcular la forma reciente."""
        return self.get(f"{CMP}/player/{player_id}/league/{league_id}?x-lang=es")

    def make_bid(self, league_id: str, market_id: str, bid_amount: int) -> Any:
        return self.post(f"{CMP}/league/{league_id}/market/{market_id}/bid?x-lang=es", json={"money": bid_amount})

    def cancel_bid(self, league_id: str, market_id: str, bid_id: str) -> Any:
        return self.delete(f"{CMP}/league/{league_id}/market/{market_id}/bid/{bid_id}/cancel?x-lang=es")

    def sell_player_to_market(self, league_id: str, player_id: str, sale_price: int) -> Any:
        return self.post(
            f"{CMP}/league/{league_id}/market/sell?x-lang=es",
            json={"playerId": player_id, "salePrice": sale_price},
        )

    # -- ofertas recibidas por tus jugadores en venta --------------------
    def get_player_offer(self, league_id: str, player_team_id: str) -> Any:
        """Ofertas que otros managers han hecho por uno de tus jugadores
        puestos en venta (necesitas `player_team_id`, no el id global)."""
        return self.get(f"{CMP}/league/{league_id}/playerTeam/{player_team_id}/offer?x-lang=es")

    def accept_offer(self, league_id: str, market_id: str, offer_id: str, offer_money: int) -> Any:
        """`market_id` es el id de TU anuncio de venta (no del jugador). La
        API exige `offerMoney` en el body como confirmación del importe que
        se acepta; sin él responde 400."""
        return self.post(
            f"{CMP}/league/{league_id}/market/{market_id}/offer/{offer_id}/accept?x-lang=es",
            json={"offerMoney": offer_money},
        )

    def decline_offer(self, league_id: str, market_id: str, offer_id: str) -> Any:
        return self.post(f"{CMP}/league/{league_id}/market/{market_id}/offer/{offer_id}/reject?x-lang=es")

    # -- clausulazos ------------------------------------------------------
    def pay_buyout_clause(self, league_id: str, player_team_id: str, buyout_clause_to_pay: int) -> Any:
        """Paga la cláusula de rescisión de `player_team_id` (el id de la
        FICHA del jugador en el equipo rival, no el id global del jugador) y
        te lo lleva a tu equipo. Sin `?x-lang=es`: así lo llama la app oficial
        para este endpoint en concreto."""
        return self.post(
            f"{CMP}/league/{league_id}/buyout/{player_team_id}/pay",
            json={"buyoutClauseToPay": buyout_clause_to_pay},
        )

    def increase_buyout_clause(self, league_id: str, player_id: str, factor: float, value_to_increase: int) -> Any:
        """Sube la cláusula de uno de tus propios jugadores (para protegerlo
        de que te lo clausulen). No usado por el bot todavía; disponible por
        si quieres montar tu propia lógica de protección."""
        return self.put(
            f"{CMP}/league/{league_id}/buyout/player?x-lang=es",
            json={"factor": factor, "playerId": player_id, "valueToIncrease": value_to_increase},
        )
