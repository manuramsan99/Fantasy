"""
Lógica (muy conservadora, y la parte menos probada del bot) para el mercado
de fichajes.

Reglas por defecto:
  - PUJAS: por cada jugador en el mercado que no sea tuyo, calcula un ratio
    puntos/precio. Si ese ratio es mejor que `market.min_value_ratio` y el
    precio de salida cabe dentro de tu presupuesto (dejando el colchón
    `market.min_budget_reserve`), puja el precio de salida tal cual (no se
    hacen pujas agresivas por encima del precio pedido).
  - VENTAS: pone en el mercado a los jugadores "sobrantes" de tu plantilla
    (los que quedarían fuera del once en cualquier formación razonable y que
    están entre los peores puntuados de su posición) al precio de mercado
    (`marketValue`) que reporta la API, si `market.enabled_sell` está activo.
    Además, en cada ejecución revisa los jugadores que YA tienes puestos en
    venta: si tienen ofertas de otros managers esperando respuesta, acepta
    siempre la más alta (no hay un umbral mínimo — así se pidió). Poner un
    jugador en venta no lo vende solo: alguien tiene que ofertar y tú tienes
    que aceptar, así que sin esto la venta se queda a medias hasta la
    siguiente vez que entres a la app a mano.

Esto es intencionadamente simple. Ajusta los umbrales en config.json a tu
gusto, o sustituye `decide_bids` / `decide_sales` por tu propia estrategia.

IMPORTANTE: la forma exacta de la respuesta de `get_market` no se ha podido
verificar sin una cuenta real. Ejecuta primero con --dry-run y revisa los
logs / usa --dump-market antes de dejar el bot en modo automático.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from form import PlayerForm

if TYPE_CHECKING:
    from market_trends import MarketTrendIndex


def _player_team_name(raw: dict) -> Optional[str]:
    player_master = raw.get("playerMaster") or raw.get("player") or {}
    team = player_master.get("team") or raw.get("team") or {}
    return team.get("name")


@dataclass
class BidDecision:
    market_id: str
    player_name: str
    bid_amount: int
    reason: str
    position_id: int = 0


@dataclass
class SaleDecision:
    player_id: str
    player_name: str
    sale_price: int
    reason: str
    position_id: int = 0


@dataclass
class OfferAcceptance:
    market_id: str
    player_team_id: str
    player_name: str
    offer_id: str
    amount: int
    position_id: int = 0


def extract_listings(market_data) -> list[dict]:
    if isinstance(market_data, dict):
        return market_data.get("elements") or market_data.get("market") or []
    return market_data or []


def find_own_listings_with_offers(market_data, team_id: str) -> list[dict]:
    """De todo el mercado, los anuncios de venta que son TUYOS
    (`discr == "marketPlayerTeam"` y `sellerTeam.id == team_id`) y que ya
    tienen alguna oferta esperando respuesta (`numberOfOffers > 0`). Cada
    elemento devuelto trae lo mínimo para pedir el detalle de ofertas
    (`get_player_offer`) y decidir cuál aceptar."""
    own: list[dict] = []
    for item in extract_listings(market_data):
        if item.get("discr") != "marketPlayerTeam":
            continue
        seller_team = item.get("sellerTeam") or {}
        if str(seller_team.get("id") or "") != str(team_id):
            continue
        if not item.get("numberOfOffers"):
            continue
        player_team = item.get("playerTeam") or {}
        player = item.get("playerMaster") or player_team.get("playerMaster") or player_team.get("player") or {}
        player_team_id = player_team.get("playerTeamId") or item.get("playerTeamId") or player_team.get("id")
        if not player_team_id:
            continue
        own.append({
            "market_id": str(item.get("id")),
            "player_team_id": str(player_team_id),
            "player_name": player.get("name") or player.get("nickname") or "?",
            "position_id": int(player.get("positionId") or player_team.get("positionId") or 0),
        })
    return own


def _extract_offers(offer_response) -> list[dict]:
    if isinstance(offer_response, dict):
        return offer_response.get("data") or offer_response.get("elements") or []
    return offer_response or []


def pick_best_offer(offer_response) -> Optional[dict]:
    """De la respuesta de get_player_offer(), la oferta pendiente de mayor
    importe (o None si no hay ninguna pendiente válida)."""
    candidates = [
        o for o in _extract_offers(offer_response)
        if o.get("id") is not None and o.get("money") and o.get("status", "pending") == "pending"
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda o: o["money"])


def decide_bids(
    market_data,
    budget: int,
    min_value_ratio: float = 3.0,
    min_budget_reserve: int = 0,
    max_bids: int = 3,
    form_by_id: Optional[dict[str, PlayerForm]] = None,
    recent_form_weight: float = 0.5,
    trend_index: Optional["MarketTrendIndex"] = None,
    position_counts: Optional[dict[int, int]] = None,
    position_limits: Optional[dict[int, int]] = None,
    base_overbid_pct: float = 0.10,
    max_overbid_pct: float = 0.35,
) -> list[BidDecision]:
    """Si se pasa `form_by_id` (player_id global -> PlayerForm, ver
    form.fetch_player_forms), el ratio puntos/precio usa una mezcla de media
    de temporada y forma reciente en vez del acumulado de temporada, para no
    perderse "chollos" de jugadores que están en racha ahora mismo aunque su
    acumulado de puntos todavía sea bajo.

    Si se pasa `trend_index` (ver market_trends.get_market_trend_index), se
    añade al motivo si el precio de ese jugador está subiendo de verdad en
    el mercado real ahora mismo — un chollo que además está a punto de
    encarecerse es más urgente que uno que lleva tiempo estable.

    Pujar justo el precio de salida casi nunca gana en una liga con más
    managers pujando por el mismo chollo, así que la puja real sube un
    porcentaje sobre ese precio: `base_overbid_pct` (10% por defecto) para
    un candidato justo en el umbral `min_value_ratio`, escalando
    proporcionalmente con lo bueno que sea el ratio (el doble de ratio =
    el doble de sobreprecio) hasta `max_overbid_pct` (35% por defecto) como
    tope, para no acabar pagando de más por un chollo mediocre.

    `position_counts` (cuántos jugadores tienes ya en plantilla por
    position_id) y `position_limits` (tope por position_id) evitan
    desequilibrar la plantilla: aunque el mejor ratio de la tanda sea un
    defensa, si ya tienes `position_limits[2]` defensas no se puja por más
    y el hueco se lo lleva el siguiente mejor candidato en una posición que
    sí lo necesite. La selección es voraz teniendo en cuenta el presupuesto
    YA comprometido por pujas anteriores de la misma tanda (antes cada
    puja se comparaba contra el presupuesto total sin descontar las demás,
    lo que podía sugerir varias pujas que juntas no cabían)."""
    listings = extract_listings(market_data)
    available_budget = budget - min_budget_reserve
    form_by_id = form_by_id or {}
    counts = dict(position_counts or {})
    limits = position_limits or {}

    candidates = []
    for listing in listings:
        player = listing.get("playerMaster") or listing.get("player") or listing
        price = listing.get("salePrice") or listing.get("price") or listing.get("money")
        points = player.get("points") or player.get("totalPoints") or 0
        market_id = listing.get("id") or listing.get("marketId")
        name = player.get("name") or player.get("nickname") or "?"
        player_id = str(player.get("id") or "")
        position_id = int(player.get("positionId") or 0)

        if not price or not market_id:
            continue

        form = form_by_id.get(player_id)
        score = form.blended_score(recent_form_weight) if form else points
        ratio = score / price * 1_000_000  # normaliza a "puntos por millón"
        if ratio < min_value_ratio:
            continue

        if min_value_ratio > 0:
            overbid_pct = min(max_overbid_pct, base_overbid_pct * (ratio / min_value_ratio))
        else:
            overbid_pct = base_overbid_pct
        bid_amount = int(round(price * (1 + overbid_pct)))

        if form:
            reason = (
                f"forma reciente {form.recent_avg:.1f} pts/jorn. (temporada {form.season_avg:.1f}) "
                f"- precio de salida {price:,}, pujamos {bid_amount:,} (+{overbid_pct * 100:.0f}%) - ratio {ratio:.2f}"
            )
        else:
            reason = (
                f"{points} pts - precio de salida {price:,}, pujamos {bid_amount:,} "
                f"(+{overbid_pct * 100:.0f}%) - ratio {ratio:.2f}"
            )

        if trend_index is not None:
            trend = trend_index.find(name, position_id=position_id, team_name=_player_team_name(player))
            if trend and trend.is_rising:
                reason += f" · subiendo de precio de verdad (+{trend.change_pct_1d:.1f}% recientemente)"

        candidates.append((ratio, BidDecision(
            market_id=str(market_id),
            player_name=name,
            bid_amount=bid_amount,
            reason=reason,
            position_id=position_id,
        )))

    candidates.sort(key=lambda c: c[0], reverse=True)

    picked: list[BidDecision] = []
    remaining_budget = available_budget
    for _, bid in candidates:
        if len(picked) >= max_bids:
            break
        if bid.bid_amount > remaining_budget:
            continue
        limit = limits.get(bid.position_id)
        if limit is not None and counts.get(bid.position_id, 0) >= limit:
            continue
        picked.append(bid)
        remaining_budget -= bid.bid_amount
        counts[bid.position_id] = counts.get(bid.position_id, 0) + 1

    return picked


def decide_sales(
    roster,  # list[lineup.RosterPlayer]
    starters_ids: set[str],
    worst_n_per_position: int = 1,
    min_gain_pct_to_sell: Optional[float] = None,
    form_by_id: Optional[dict[str, PlayerForm]] = None,
    trend_index: Optional["MarketTrendIndex"] = None,
    min_price_drop_pct_to_sell: Optional[float] = None,
    min_ratio_gap_to_sell_worst: Optional[float] = 0.4,
) -> list[SaleDecision]:
    """Sugiere vender a jugadores del banquillo (nunca titulares: la
    alineación manda). Varias señales, que se combinan sin duplicar jugador:

    - El/los peor(es) del banquillo por posición según puntos de temporada
      (el "último" de cada posición). Por defecto (`min_ratio_gap_to_sell_worst`
      no es None) esto es CONDICIONAL: solo se marca para vender si su ratio
      puntos/valor de mercado se queda muy por detrás (esa fracción, p.ej.
      0.4 = 40% peor) del MEJOR ratio que tengas en tu plantilla en esa misma
      posición (titular o no) — así se renueva al eslabón más débil de cada
      posición cuando de verdad desentona, no solo porque le tocaba ser el
      último por posición. Con `min_ratio_gap_to_sell_worst=None` se vuelve
      incondicional (comportamiento previo a esta opción: siempre el peor).
    - Plusvalía (si `min_gain_pct_to_sell` no es None): cualquier suplente
      cuyo valor de mercado actual supere en ese % lo que pagaste por él
      (`purchasePrice`, viene directo de la API, sin llamadas extra) es
      candidato a vender para asegurar la ganancia — esto es lo que hace
      subir tu patrimonio, más allá de simplemente quitarte peso muerto.
      Si además se pasa `form_by_id` y el jugador está de capa caída
      (trend_ratio < 1), se marca como más urgente en el motivo.
    - Caída real de precio (si se pasan `trend_index` y
      `min_price_drop_pct_to_sell`): cualquier suplente cuyo valor de
      mercado REAL (futbolfantasy.com, no una aproximación) esté cayendo
      más de ese % es candidato a vender, tenga o no plusvalía todavía —
      esta es la señal más fiable de "jugador hinchado" porque no depende
      de lo que pagaste ni de una aproximación por puntos.
    """
    from collections import defaultdict

    form_by_id = form_by_id or {}
    bench_by_position: dict[int, list] = defaultdict(list)
    for p in roster:
        if p.player_team_id not in starters_ids:
            bench_by_position[p.position_id].append(p)

    # Mejor ratio puntos/valor por posición en TODA la plantilla (titulares
    # incluidos): es la referencia contra la que se mide "muy atrás".
    best_ratio_by_position: dict[int, float] = {}
    if min_ratio_gap_to_sell_worst is not None:
        for p in roster:
            value = p.market_value
            ratio = (p.points / value * 1_000_000) if value else 0.0
            if ratio > best_ratio_by_position.get(p.position_id, 0.0):
                best_ratio_by_position[p.position_id] = ratio

    sales: dict[str, SaleDecision] = {}

    for pos, players in bench_by_position.items():
        players.sort(key=lambda p: p.points)
        for p in players[:worst_n_per_position]:
            market_value = p.raw.get("marketValue") or p.raw.get("playerMaster", {}).get("marketValue")
            if not market_value:
                continue

            if min_ratio_gap_to_sell_worst is not None:
                best_ratio = best_ratio_by_position.get(pos, 0.0)
                if best_ratio <= 0:
                    continue  # sin referencia fiable en tu plantilla para esta posición
                worst_ratio = p.points / market_value * 1_000_000
                gap = (best_ratio - worst_ratio) / best_ratio
                if gap < min_ratio_gap_to_sell_worst:
                    continue  # no se queda tan atrás todavía, no hace falta renovarlo ya
                reason = (
                    f"el más flojo de tu posición y muy por detrás en ratio: {worst_ratio:.2f} frente a tu "
                    f"mejor jugador ahí ({best_ratio:.2f}, -{gap * 100:.0f}%) — momento de renovarlo"
                )
            else:
                reason = f"peor del banquillo en su posición ({p.points:.1f} pts)"

            sales[p.player_team_id] = SaleDecision(
                player_id=p.player_team_id,
                player_name=p.name,
                sale_price=int(market_value),
                reason=reason,
                position_id=p.position_id,
            )

    if min_gain_pct_to_sell is not None:
        for players in bench_by_position.values():
            for p in players:
                if p.player_team_id in sales:
                    continue
                if not p.purchase_price or p.unrealized_gain_pct < min_gain_pct_to_sell:
                    continue
                reason = f"plusvalía +{p.unrealized_gain_pct * 100:.0f}% ({p.unrealized_gain:,.0f}) desde que lo fichaste"
                form = form_by_id.get(p.player_id)
                if form and form.trend_ratio < 1:
                    reason += f" y forma a la baja ({form.recent_avg:.1f} vs {form.season_avg:.1f} pts/jorn.) — véndelo antes de que baje más"
                sales[p.player_team_id] = SaleDecision(
                    player_id=p.player_team_id,
                    player_name=p.name,
                    sale_price=int(p.market_value),
                    reason=reason,
                    position_id=p.position_id,
                )

    if trend_index is not None:
        for players in bench_by_position.values():
            for p in players:
                team_name = _player_team_name(p.raw)
                trend = trend_index.find(p.name, position_id=p.position_id, team_name=team_name)
                if not trend:
                    continue
                if p.player_team_id in sales:
                    if trend.is_falling:
                        sales[p.player_team_id].reason += (
                            f" · confirmado: cayendo {trend.change_pct_1d:.1f}% en el mercado real"
                        )
                    continue
                if min_price_drop_pct_to_sell is None or trend.change_pct_1d > -min_price_drop_pct_to_sell:
                    continue
                sales[p.player_team_id] = SaleDecision(
                    player_id=p.player_team_id,
                    player_name=p.name,
                    sale_price=int(p.market_value),
                    reason=(
                        f"cayendo {trend.change_pct_1d:.1f}% ({trend.change_1d:,.0f}) en el mercado real "
                        f"(futbolfantasy.com) — hinchado y bajando ya, aunque no fuera el peor del banquillo"
                    ),
                    position_id=p.position_id,
                )

    return list(sales.values())
