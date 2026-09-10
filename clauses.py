"""
Lógica para "clausulazos": fichar jugadores de otros equipos de tu liga
pagando su cláusula de rescisión.

A diferencia de una puja de mercado, aquí el precio no se negocia: o pagas
la cláusula exacta que marca la API o no hay operación. Es también la
acción más agresiva que puede tomar el bot (gasta presupuesto de golpe y
"roba" un jugador a otro manager de tu liga), así que hay dos modos:

  - TARGETS CONCRETOS (recomendado): pones nombres de jugadores en
    `clauses.target_players` en config.json y el bot los ficha en cuanto su
    cláusula esté desbloqueada y te lo puedas permitir, sin mirar ratio
    puntos/precio.
  - AUTO (opt-in, `clauses.enabled_auto`): además de los targets, rastrea
    TODAS las cláusulas desbloqueadas de la liga y paga las que tengan buen
    ratio puntos/precio, igual que `market.decide_bids`.

Una cláusula está "bloqueada" un tiempo tras cada operación sobre ese
jugador (fichaje, subida de cláusula...); mientras `buyoutClauseLockedEndTime`
no haya pasado, no se puede pagar.

IMPORTANTE: igual que market.py, esto no se ha podido validar contra una
cuenta real. Ejecuta primero con --dry-run / --dump-clauses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from form import PlayerForm

if TYPE_CHECKING:
    from market_trends import MarketTrendIndex


def _player_team_name(raw: dict) -> Optional[str]:
    player_master = raw.get("playerMaster") or raw.get("player") or {}
    team = player_master.get("team") or raw.get("team") or {}
    return team.get("name")


@dataclass
class ClauseTarget:
    player_team_id: str
    player_id: str
    player_name: str
    position_id: int
    points: float
    clause_amount: int
    team_id: str
    owner_name: str
    is_locked: bool
    is_shielded: bool = False  # el dueño lo ha BLINDADO -> no se le puede pagar la cláusula
    raw: dict = field(default_factory=dict)

    @property
    def is_payable_now(self) -> bool:
        return not self.is_locked and not self.is_shielded


@dataclass
class ClausulazoDecision:
    player_team_id: str
    player_name: str
    owner_name: str
    amount: int
    reason: str
    position_id: int = 0
    is_named_target: bool = False


def _is_locked(locked_until: Optional[str]) -> bool:
    if not locked_until:
        return False
    try:
        unlock_dt = datetime.fromisoformat(locked_until.replace("Z", "+00:00"))
    except ValueError:
        return False
    return unlock_dt > datetime.now(timezone.utc)


def extract_clause_targets(rival_teams: list[tuple[str, str, dict]]) -> list[ClauseTarget]:
    """`rival_teams`: lista de (team_id, owner_name, team_data) de equipos
    QUE NO SON el tuyo (team_data = respuesta de get_team_data por rival).
    Devuelve un ClauseTarget por cada jugador rival que tiene cláusula
    (esté o no bloqueada ahora mismo)."""
    targets: list[ClauseTarget] = []
    for team_id, owner_name, team_data in rival_teams:
        raw_players = (
            team_data.get("players")
            or (team_data.get("team") or {}).get("players")
            or []
        )
        for entry in raw_players:
            clause = entry.get("buyoutClause")
            if not clause:
                continue
            player = entry.get("playerMaster") or entry.get("player") or entry
            player_team_id = entry.get("playerTeamId") or entry.get("id") or player.get("id")
            if player_team_id is None:
                continue
            position_id = entry.get("positionId") or player.get("positionId") or 0
            points = entry.get("points") or player.get("points") or player.get("totalPoints") or 0
            targets.append(
                ClauseTarget(
                    player_team_id=str(player_team_id),
                    player_id=str(player.get("id") or ""),
                    player_name=player.get("name") or player.get("nickname") or "?",
                    position_id=int(position_id or 0),
                    points=float(points or 0),
                    clause_amount=int(clause),
                    team_id=str(team_id),
                    owner_name=owner_name or "?",
                    is_locked=_is_locked(entry.get("buyoutClauseLockedEndTime")),
                    is_shielded=bool(entry.get("isShielded")),
                    raw=entry,
                )
            )
    return targets


def decide_clausulazos(
    targets: list[ClauseTarget],
    budget: int,
    target_player_names: Optional[set[str]] = None,
    enabled_auto: bool = False,
    min_value_ratio: float = 5.0,
    min_budget_reserve: int = 0,
    max_per_run: int = 1,
    form_by_id: Optional[dict[str, PlayerForm]] = None,
    recent_form_weight: float = 0.5,
    trend_index: Optional["MarketTrendIndex"] = None,
    position_counts: Optional[dict[int, int]] = None,
    position_limits: Optional[dict[int, int]] = None,
) -> list[ClausulazoDecision]:
    """`form_by_id` (opcional, ver form.fetch_player_forms) mezcla la media
    de temporada con la forma reciente del jugador para el ratio del modo
    automático, igual que en market.decide_bids. `trend_index` (opcional,
    ver market_trends.get_market_trend_index) añade al motivo si el
    jugador está subiendo de precio de verdad ahora mismo.

    `position_counts`/`position_limits` (igual que en market.decide_bids)
    evitan desequilibrar la plantilla — pero SOLO se aplican a los
    candidatos del modo automático: un `target_players` es una decisión
    tuya explícita y siempre se respeta, tope de posición o no."""
    target_player_names = {n.lower() for n in (target_player_names or set())}
    available_budget = budget - min_budget_reserve
    form_by_id = form_by_id or {}
    counts = dict(position_counts or {})
    limits = position_limits or {}

    candidates: list[tuple[tuple[int, float], ClausulazoDecision]] = []
    for t in targets:
        if t.is_locked or t.is_shielded or t.clause_amount <= 0:
            continue

        is_named_target = t.player_name.lower() in target_player_names
        if not is_named_target and not enabled_auto:
            continue

        form = form_by_id.get(t.player_id)
        score = form.blended_score(recent_form_weight) if form else t.points
        ratio = (score / t.clause_amount) * 1_000_000 if t.clause_amount else 0.0
        if not is_named_target and ratio < min_value_ratio:
            continue

        if is_named_target:
            reason = "objetivo marcado en config (clauses.target_players)"
        elif form:
            reason = (
                f"forma reciente {form.recent_avg:.1f} pts/jorn. (temporada {form.season_avg:.1f}) "
                f"por {t.clause_amount:,} - ratio {ratio:.2f}"
            )
        else:
            reason = f"{t.points} pts por {t.clause_amount:,} - ratio {ratio:.2f}"

        if trend_index is not None:
            trend = trend_index.find(t.player_name, position_id=t.position_id, team_name=_player_team_name(t.raw))
            if trend and trend.is_rising:
                reason += f" · subiendo de precio de verdad (+{trend.change_pct_1d:.1f}% recientemente)"

        # Los targets concretos siempre priman sobre los automáticos; entre
        # targets/automáticos empatados, gana el de mejor ratio.
        priority = (1 if is_named_target else 0, ratio)
        candidates.append((priority, ClausulazoDecision(
            player_team_id=t.player_team_id,
            player_name=t.player_name,
            owner_name=t.owner_name,
            amount=t.clause_amount,
            reason=reason,
            position_id=t.position_id,
            is_named_target=is_named_target,
        )))

    candidates.sort(key=lambda c: c[0], reverse=True)

    picked: list[ClausulazoDecision] = []
    remaining_budget = available_budget
    counts_after = dict(counts)
    for _, decision in candidates:
        if len(picked) >= max_per_run:
            break
        if decision.amount > remaining_budget:
            continue
        if not decision.is_named_target:
            limit = limits.get(decision.position_id)
            if limit is not None and counts_after.get(decision.position_id, 0) >= limit:
                continue
        picked.append(decision)
        remaining_budget -= decision.amount
        counts_after[decision.position_id] = counts_after.get(decision.position_id, 0) + 1

    return picked
