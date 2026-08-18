"""
Lógica para elegir automáticamente la mejor alineación posible.

Estrategia (configurable, ver config.example.json):
  - Para cada formación válida (portero + N defensas + M centrocampistas +
    K delanteros), coge los jugadores de tu plantilla con más puntos en cada
    posición hasta completar la formación.
  - Si `avoid_injured_suspended` está activo, ignora jugadores marcados como
    'injured' o 'suspended' (siguen contando como "en plantilla" pero no se
    alinean), ya que normalmente puntúan 0.
  - Se prueban todas las formaciones disponibles y se elige la de mayor
    puntuación total combinada.

positionId en la API: 1=Portero, 2=Defensa, 3=Centrocampista, 4=Delantero.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Formaciones habituales de LaLiga Fantasy como fallback si
# get_free_formations() no devuelve nada usable. Formato: [GK, DEF, MID, FWD].
FALLBACK_FORMATIONS = [
    [1, 3, 4, 3],
    [1, 3, 5, 2],
    [1, 4, 3, 3],
    [1, 4, 4, 2],
    [1, 4, 5, 1],
    [1, 5, 3, 2],
    [1, 5, 4, 1],
]

POSITION_NAMES = {1: "Portero", 2: "Defensa", 3: "Centrocampista", 4: "Delantero"}

UNAVAILABLE_STATUSES = {"injured", "suspended", "out_of_league"}


@dataclass
class RosterPlayer:
    player_team_id: str
    name: str
    position_id: int
    points: float
    status: str = "ok"
    player_id: str = ""  # id GLOBAL del jugador (para get_player_details), distinto de player_team_id
    purchase_price: float = 0.0  # lo que pagaste por él; 0 si no se sabe (p.ej. estaba desde el inicio)
    projected_score: Optional[float] = None  # si hay forma reciente calculada, puntos/jornada estimados
    raw: dict = field(default_factory=dict)

    @property
    def is_available(self) -> bool:
        return self.status not in UNAVAILABLE_STATUSES

    @property
    def effective_points(self) -> float:
        """Métrica usada para elegir/ordenar el once: `projected_score` si se
        ha calculado forma reciente (ver form.py), si no los puntos de
        temporada de toda la vida. Sin forma reciente activada, esto es
        exactamente `points` (comportamiento sin cambios)."""
        return self.points if self.projected_score is None else self.projected_score

    @property
    def market_value(self) -> float:
        return float(self.raw.get("marketValue") or self.raw.get("playerMaster", {}).get("marketValue") or 0)

    @property
    def unrealized_gain(self) -> float:
        """Plusvalía si lo vendieras ahora al valor de mercado actual. 0 si
        no se conoce el precio de compra (purchase_price=0)."""
        if not self.purchase_price:
            return 0.0
        return self.market_value - self.purchase_price

    @property
    def unrealized_gain_pct(self) -> float:
        if not self.purchase_price:
            return 0.0
        return self.unrealized_gain / self.purchase_price


def normalize_roster(team_data: dict) -> list[RosterPlayer]:
    """Convierte la respuesta de get_team_data / get_current_lineup en una
    lista plana de RosterPlayer. Escrito de forma defensiva porque el shape
    exacto de la respuesta no se ha podido verificar sin una cuenta real:
    revisa con `--dump-roster` si algo no encaja y ajusta aquí.
    """
    # La respuesta suele traer los jugadores en team_data["players"] o
    # team_data["team"]["players"]; cada elemento puede anidar el jugador en
    # "playerMaster"/"player" o traer los campos ya aplanados.
    raw_players = (
        team_data.get("players")
        or (team_data.get("team") or {}).get("players")
        or []
    )

    roster: list[RosterPlayer] = []
    for entry in raw_players:
        player_info = entry.get("playerMaster") or entry.get("player") or entry
        position_id = (
            entry.get("positionId")
            or player_info.get("positionId")
            or player_info.get("position")
        )
        points = (
            entry.get("points")
            or player_info.get("points")
            or player_info.get("totalPoints")
            or 0
        )
        status = (
            entry.get("playerStatus")
            or player_info.get("playerStatus")
            or "ok"
        )
        player_team_id = entry.get("playerTeamId") or entry.get("id") or player_info.get("id")
        name = player_info.get("name") or player_info.get("nickname") or "?"
        player_id = player_info.get("id") or entry.get("playerId")
        purchase_price = entry.get("purchasePrice") or 0

        if player_team_id is None or position_id is None:
            continue

        roster.append(
            RosterPlayer(
                player_team_id=str(player_team_id),
                name=name,
                position_id=int(position_id),
                points=float(points or 0),
                status=status,
                player_id=str(player_id) if player_id is not None else "",
                purchase_price=float(purchase_price or 0),
                raw=entry,
            )
        )
    return roster


def count_positions(roster: list[RosterPlayer]) -> dict[int, int]:
    """Cuántos jugadores hay en plantilla por position_id (1=Portero,
    2=Defensa, 3=Centrocampista, 4=Delantero). Base para no desequilibrar
    la plantilla al pujar/clausular — ver `market.decide_bids` /
    `clauses.decide_clausulazos` (`position_counts`/`position_limits`)."""
    counts: dict[int, int] = {}
    for p in roster:
        counts[p.position_id] = counts.get(p.position_id, 0) + 1
    return counts


def _normalize_formation(nums: list[int]) -> Optional[list[int]]:
    """Normaliza a nuestro formato interno [GK, DEF, MID, FWD]. La API real
    (comprobado contra una cuenta real) devuelve las formaciones como
    "DEF,MID,FWD" (3 números, SIN el portero, p.ej. "5,4,1") — hay que
    anteponerle el portero. Si ya vienen 4 números, se asume que el
    primero ya es el portero y se dejan tal cual."""
    if len(nums) == 3:
        return [1, *nums]
    if len(nums) == 4:
        return nums
    return None


def get_formations(client) -> list[list[int]]:
    try:
        data = client.get_free_formations()
    except Exception:
        return FALLBACK_FORMATIONS

    formations: list[list[int]] = []
    items = data.get("elements") if isinstance(data, dict) else data
    if not items:
        return FALLBACK_FORMATIONS

    for item in items:
        # Formato real observado: string "DEF,MID,FWD" separado por comas
        # y sin portero (p.ej. "5,4,1"). Se aceptan también variantes con
        # guión o ya en lista/dict por si la API cambia de forma.
        nums: Optional[list[int]] = None
        if isinstance(item, str):
            sep = "," if "," in item else "-"
            try:
                nums = [int(x) for x in item.split(sep)]
            except ValueError:
                continue
        elif isinstance(item, list):
            nums = [int(x) for x in item]
        elif isinstance(item, dict) and "tacticalFormation" in item:
            nums = [int(x) for x in item["tacticalFormation"]]

        if nums is None:
            continue
        normalized = _normalize_formation(nums)
        if normalized:
            formations.append(normalized)

    return formations or FALLBACK_FORMATIONS


@dataclass
class BestLineup:
    formation: list[int]
    goalkeeper: RosterPlayer
    defenders: list[RosterPlayer]
    midfielders: list[RosterPlayer]
    strikers: list[RosterPlayer]
    total_points: float

    @property
    def starters(self) -> list[RosterPlayer]:
        return [self.goalkeeper] + self.defenders + self.midfielders + self.strikers

    @property
    def captain(self) -> RosterPlayer:
        """El titular con más puntos esperados es quien más rédito saca del
        multiplicador de capitán (puntos x2). No tiene sentido nombrar
        capitán a un suplente: no juega, así que ni entra en la selección."""
        return max(self.starters, key=lambda p: p.effective_points)

    def to_payload(self, include_captain: bool = True) -> dict:
        payload = {
            "goalkeeper": self.goalkeeper.player_team_id,
            "defender": [p.player_team_id for p in self.defenders],
            "midfield": [p.player_team_id for p in self.midfielders],
            "striker": [p.player_team_id for p in self.strikers],
            # La API espera "DEF,MID,FWD" SIN el portero (confirmado con un
            # 400 real: "5" is not a valid number of players (expected 1)
            # al mandar los 4 números — self.formation es [GK,DEF,MID,FWD]
            # en nuestro uso interno, así que se recorta el primero al enviar.
            "tactical_formation": self.formation[1:],
        }
        if include_captain:
            # Nombre de campo deducido leyendo la respuesta de tu propia
            # cuenta en GET /teams/{id}/lineup (formation.captain), NO
            # verificado en el sentido de escritura (PUT): no hay ningún
            # proyecto de referencia que lo reconstruya, así que revisa en
            # la app oficial tras el primer envío con dry_run=false que el
            # capitán se haya marcado de verdad. Si la API lo rechaza o lo
            # ignora, pon lineup.assign_captain=false en config.json.
            payload["captain"] = self.captain.player_team_id
        return payload

    def describe(self) -> str:
        lines = [f"Formación {'-'.join(str(x) for x in self.formation)} — {self.total_points:.1f} pts (criterio de selección)"]
        captain_id = self.captain.player_team_id

        def fmt(p: RosterPlayer) -> str:
            tag = " (C)" if p.player_team_id == captain_id else ""
            return f"{p.name}{tag} ({p.effective_points:.1f})"

        lines.append(f"  POR: {fmt(self.goalkeeper)}")
        lines.append("  DEF: " + ", ".join(fmt(p) for p in self.defenders))
        lines.append("  MED: " + ", ".join(fmt(p) for p in self.midfielders))
        lines.append("  DEL: " + ", ".join(fmt(p) for p in self.strikers))
        return "\n".join(lines)


def _best_from_formations(
    by_position: dict[int, list[RosterPlayer]], formations: list[list[int]], min_strikers: int = 0
) -> Optional[BestLineup]:
    best: Optional[BestLineup] = None
    for formation in formations:
        if len(formation) != 4:
            continue
        gk_n, def_n, mid_n, fwd_n = formation
        if fwd_n < min_strikers:
            continue  # no cumple el mínimo de delanteros exigido
        if (
            len(by_position[1]) < gk_n
            or len(by_position[2]) < def_n
            or len(by_position[3]) < mid_n
            or len(by_position[4]) < fwd_n
        ):
            continue  # no hay suficientes jugadores disponibles para esta formación

        gk = by_position[1][:gk_n]
        defs = by_position[2][:def_n]
        mids = by_position[3][:mid_n]
        fwds = by_position[4][:fwd_n]
        total = sum(p.effective_points for p in gk + defs + mids + fwds)

        if best is None or total > best.total_points:
            best = BestLineup(
                formation=formation,
                goalkeeper=gk[0],
                defenders=defs,
                midfielders=mids,
                strikers=fwds,
                total_points=total,
            )
    return best


def pick_best_lineup(
    roster: list[RosterPlayer],
    formations: list[list[int]],
    avoid_injured_suspended: bool = True,
    min_strikers: int = 0,
) -> Optional[BestLineup]:
    """`min_strikers` descarta formaciones con menos delanteros que ese
    número al elegir la mejor alineación (p.ej. 2 para no acabar nunca con
    un solo delantero, que es quien más puntos puede dar si marca). Si no
    hay ninguna formación válida que lo cumpla con los delanteros
    disponibles (por lesiones, plantilla corta...), se relaja la exigencia
    en vez de no alinear a nadie."""
    by_position: dict[int, list[RosterPlayer]] = {1: [], 2: [], 3: [], 4: []}
    for p in roster:
        if p.position_id in by_position:
            if avoid_injured_suspended and not p.is_available:
                continue
            by_position[p.position_id].append(p)

    for pos in by_position.values():
        pos.sort(key=lambda p: p.effective_points, reverse=True)

    best = _best_from_formations(by_position, formations, min_strikers=min_strikers)
    if best is None and min_strikers:
        best = _best_from_formations(by_position, formations, min_strikers=0)
    return best
