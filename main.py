#!/usr/bin/env python3
"""
Bot de LaLiga Fantasy: alinea automáticamente el mejor once disponible y
(opcionalmente) gestiona pujas/ventas sencillas en el mercado.

Uso:
    python main.py --config config.json
    python main.py --config config.json --dump-roster   # depuración
    python main.py --config config.json --dump-market    # depuración

Ver README.md para el contexto completo (riesgos, cómo obtener credenciales,
cómo programar la ejecución periódica).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Optional

import auth
from api_client import ApiError, FantasyClient
import clauses as clauses_mod
import form as form_mod
import lineup as lineup_mod
import market as market_mod
import market_trends as market_trends_mod
import schedule as schedule_mod

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("laliga_bot")

# 1=Portero, 2=Defensa, 3=Centrocampista, 4=Delantero. Da para cualquier
# formación de FALLBACK_FORMATIONS (DEF 3-5, MED 3-5, DEL 1-3) con banquillo
# de sobra en cada posición, sin dejar que pujas/clausulazos se concentren
# todos en una sola.
DEFAULT_POSITION_LIMITS = {1: 2, 2: 6, 3: 6, 4: 4}


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def discover_league_and_team(client: FantasyClient) -> tuple[str, str]:
    user = client.get_current_user()
    user_data = user.get("data", user) if isinstance(user, dict) else user
    user_id = str(user_data.get("id") or user_data.get("userId") or user_data.get("managerId") or "")

    leagues = client.get_leagues()
    if not leagues:
        raise RuntimeError("No se encontraron ligas para este usuario.")
    league_id = str(leagues[0].get("id"))
    log.info("Liga detectada: %s (%s)", leagues[0].get("name"), league_id)

    ranking = client.get_league_ranking(league_id)
    team_id = None
    for entry in ranking:
        team = entry.get("team", entry)
        manager = team.get("manager", {}) if isinstance(team, dict) else {}
        candidate_ids = {
            str(entry.get("userId") or ""),
            str(team.get("userId") or ""),
            str(manager.get("id") or ""),
            str(manager.get("userId") or ""),
        }
        if user_id and user_id in candidate_ids:
            team_id = str(team.get("id") or entry.get("id"))
            break

    if not team_id:
        raise RuntimeError(
            "No se pudo identificar tu equipo dentro de la liga automáticamente. "
            "Rellena 'league_id' y 'team_id' a mano en config.json (puedes verlos "
            "en la URL de la app web de LaLiga Fantasy cuando entras a tu equipo)."
        )
    log.info("Equipo detectado: team_id=%s", team_id)
    return league_id, team_id


def apply_recent_form(client: FantasyClient, league_id: str, roster: list, weight: float, last_n: int) -> None:
    """Rellena `projected_score` en cada RosterPlayer a partir de su forma
    reciente (una llamada a get_player_details por jugador). Solo se llama
    cuando `weight > 0` en config, para no gastar peticiones de más por
    defecto."""
    player_ids = {p.player_id for p in roster if p.player_id}
    forms = form_mod.fetch_player_forms(client, league_id, player_ids, last_n=last_n)
    for p in roster:
        f = forms.get(p.player_id)
        if f:
            p.projected_score = f.blended_score(weight)


def run_lineup(client: FantasyClient, cfg: dict, league_id: str, team_id: str, dry_run: bool, dump_only: bool) -> None:
    team_data = client.get_team_data(league_id, team_id)
    if dump_only:
        print(json.dumps(team_data, indent=2, ensure_ascii=False)[:5000])
        return

    roster = lineup_mod.normalize_roster(team_data)
    if not roster:
        log.warning("No se pudo leer la plantilla (roster vacío tras normalizar). Prueba --dump-roster.")
        return

    form_weight = cfg["lineup"].get("recent_form_weight", 0.0)
    if form_weight:
        apply_recent_form(client, league_id, roster, form_weight, cfg["lineup"].get("recent_form_jornadas", 5))

    formations = lineup_mod.get_formations(client)
    best = lineup_mod.pick_best_lineup(
        roster, formations,
        avoid_injured_suspended=cfg["lineup"].get("avoid_injured_suspended", True),
        min_strikers=cfg["lineup"].get("min_strikers", 2),
    )
    if not best:
        log.warning("No se pudo calcular ninguna alineación válida con la plantilla actual.")
        return

    log.info("Mejor alineación encontrada:\n%s", best.describe())

    if dry_run:
        log.info("[DRY RUN] No se envía la alineación (dry_run=true en config.json).")
        return

    assign_captain = cfg["lineup"].get("assign_captain", True)
    try:
        client.update_lineup(team_id, best.to_payload(include_captain=assign_captain))
        log.info("Alineación actualizada correctamente.")
        if assign_captain:
            log.info(
                "Capitán enviado: %s. Campo no verificado en escritura (ver README) — "
                "comprueba en la app oficial que se haya aplicado.",
                best.captain.name,
            )
    except ApiError as e:
        log.error("Fallo al actualizar la alineación: %s", e)


def run_market(
    client: FantasyClient, cfg: dict, league_id: str, team_id: str, dry_run: bool, dump_only: bool,
    trend_index=None, position_limits=None,
) -> Optional[dict]:
    """Devuelve el conteo de jugadores por posición que quedaría tras
    aplicar (o simular, en dry_run) las pujas/ventas de esta ejecución —
    `run_clauses` lo reutiliza para no desequilibrar la plantilla entre
    ambos mecanismos de fichaje en la misma tanda. None si el módulo está
    desactivado o en modo --dump (no hay nada que continuar)."""
    market_cfg = cfg.get("market", {})
    if not market_cfg.get("enabled"):
        log.info("Módulo de mercado desactivado en config.json (market.enabled=false).")
        return None

    market_data = client.get_market(league_id)
    if dump_only:
        print(json.dumps(market_data, indent=2, ensure_ascii=False)[:5000])
        return None

    team_data = client.get_team_data(league_id, team_id)
    roster = lineup_mod.normalize_roster(team_data)
    position_counts = lineup_mod.count_positions(roster)

    use_recent_form = market_cfg.get("use_recent_form", False)
    recent_form_weight = market_cfg.get("recent_form_weight", 0.5)
    recent_form_jornadas = market_cfg.get("recent_form_jornadas", 5)

    if market_cfg.get("enabled_bids"):
        money_resp = client.get_team_money(team_id)
        budget = money_resp.get("money") or money_resp.get("teamMoney") or 0

        bid_forms = {}
        if use_recent_form:
            listing_ids = set()
            for listing in market_mod.extract_listings(market_data):
                player = listing.get("playerMaster") or listing.get("player") or listing
                if player.get("id"):
                    listing_ids.add(str(player["id"]))
            bid_forms = form_mod.fetch_player_forms(client, league_id, listing_ids, last_n=recent_form_jornadas)

        bids = market_mod.decide_bids(
            market_data,
            budget=int(budget),
            min_value_ratio=market_cfg.get("min_value_ratio", 3.0),
            min_budget_reserve=market_cfg.get("min_budget_reserve", 0),
            max_bids=market_cfg.get("max_bids_per_run", 3),
            form_by_id=bid_forms,
            recent_form_weight=recent_form_weight,
            trend_index=trend_index,
            position_counts=position_counts,
            position_limits=position_limits,
            base_overbid_pct=market_cfg.get("base_overbid_pct", 0.10),
            max_overbid_pct=market_cfg.get("max_overbid_pct", 0.35),
        )
        for bid in bids:
            log.info("Puja sugerida: %s por %s (%s)", bid.player_name, f"{bid.bid_amount:,}", bid.reason)
            if not dry_run:
                try:
                    client.make_bid(league_id, bid.market_id, bid.bid_amount)
                except ApiError as e:
                    log.error("Fallo al pujar por %s: %s", bid.player_name, e)
            position_counts[bid.position_id] = position_counts.get(bid.position_id, 0) + 1

    if market_cfg.get("enabled_sell"):
        own_listings = market_mod.find_own_listings_with_offers(market_data, team_id)
        for listing in own_listings:
            try:
                offer_response = client.get_player_offer(league_id, listing["player_team_id"])
            except ApiError as e:
                log.warning("No se pudieron leer las ofertas de %s: %s", listing["player_name"], e)
                continue
            best_offer = market_mod.pick_best_offer(offer_response)
            if not best_offer:
                continue
            log.info(
                "Oferta más alta recibida por %s: %s. Aceptando (regla: siempre la mejor oferta).",
                listing["player_name"], f"{best_offer['money']:,}",
            )
            if not dry_run:
                try:
                    client.accept_offer(league_id, listing["market_id"], str(best_offer["id"]), int(best_offer["money"]))
                except ApiError as e:
                    log.error("Fallo al aceptar la oferta por %s: %s", listing["player_name"], e)
            pos = listing.get("position_id")
            if pos:
                position_counts[pos] = max(0, position_counts.get(pos, 0) - 1)

        formations = lineup_mod.get_formations(client)
        best = lineup_mod.pick_best_lineup(roster, formations, min_strikers=cfg.get("lineup", {}).get("min_strikers", 2))
        starters_ids = set()
        if best:
            starters_ids = {best.goalkeeper.player_team_id} | {
                p.player_team_id for p in best.defenders + best.midfielders + best.strikers
            }

        sell_forms = {}
        if use_recent_form:
            bench_ids = {p.player_id for p in roster if p.player_team_id not in starters_ids and p.player_id}
            sell_forms = form_mod.fetch_player_forms(client, league_id, bench_ids, last_n=recent_form_jornadas)

        sales = market_mod.decide_sales(
            roster,
            starters_ids,
            worst_n_per_position=market_cfg.get("worst_n_per_position_to_sell", 1),
            min_gain_pct_to_sell=market_cfg.get("min_gain_pct_to_sell"),
            form_by_id=sell_forms,
            trend_index=trend_index,
            min_price_drop_pct_to_sell=market_cfg.get("min_price_drop_pct_to_sell"),
            min_ratio_gap_to_sell_worst=market_cfg.get("min_ratio_gap_to_sell_worst", 0.4),
        )
        for sale in sales:
            log.info("Venta sugerida: %s por %s (%s)", sale.player_name, f"{sale.sale_price:,}", sale.reason)
            if not dry_run:
                try:
                    client.sell_player_to_market(league_id, sale.player_id, sale.sale_price)
                except ApiError as e:
                    log.error("Fallo al poner en venta a %s: %s", sale.player_name, e)
            position_counts[sale.position_id] = max(0, position_counts.get(sale.position_id, 0) - 1)

    return position_counts


def run_clauses(
    client: FantasyClient, cfg: dict, league_id: str, team_id: str, dry_run: bool, dump_only: bool,
    trend_index=None, position_limits=None, position_counts=None,
) -> None:
    clauses_cfg = cfg.get("clauses", {})
    if not clauses_cfg.get("enabled") and not dump_only:
        log.info("Módulo de clausulazos desactivado en config.json (clauses.enabled=false).")
        return

    if position_counts is None:
        # No viene de run_market (p.ej. mercado desactivado, o --dump-clauses
        # suelto): calculamos el conteo actual de la plantilla nosotros mismos.
        own_team_data = client.get_team_data(league_id, team_id)
        position_counts = lineup_mod.count_positions(lineup_mod.normalize_roster(own_team_data))

    ranking = client.get_league_ranking(league_id)
    rival_ids_and_names: list[tuple[str, str]] = []
    for entry in ranking:
        team = entry.get("team", entry)
        rival_id = str(team.get("id") or entry.get("id") or "")
        if not rival_id or rival_id == str(team_id):
            continue
        manager = team.get("manager", {}) if isinstance(team, dict) else {}
        owner_name = (
            manager.get("managerName")
            or entry.get("name")
            or team.get("name")
            or "?"
        )
        rival_ids_and_names.append((rival_id, owner_name))

    rival_teams: list[tuple[str, str, dict]] = []
    for rival_id, owner_name in rival_ids_and_names:
        try:
            team_data = client.get_team_data(league_id, rival_id)
        except ApiError as e:
            log.warning("No se pudo leer el equipo rival %s (%s): %s", owner_name, rival_id, e)
            continue
        rival_teams.append((rival_id, owner_name, team_data))

    targets = clauses_mod.extract_clause_targets(rival_teams)
    if dump_only:
        dump = [
            {
                "player_name": t.player_name,
                "owner_name": t.owner_name,
                "clause_amount": t.clause_amount,
                "is_locked": t.is_locked,
                "is_shielded": t.is_shielded,
                "payable_now": t.is_payable_now,
                "points": t.points,
            }
            for t in targets
        ]
        print(json.dumps(dump, indent=2, ensure_ascii=False)[:5000])
        return

    money_resp = client.get_team_money(team_id)
    budget = int(money_resp.get("money") or money_resp.get("teamMoney") or 0)

    clause_forms = {}
    if clauses_cfg.get("use_recent_form"):
        # Solo para candidatos "pagables" ahora mismo: desbloqueados y dentro
        # de presupuesto, para no gastar una llamada por cada jugador de la liga.
        payable_ids = {
            t.player_id for t in targets
            if t.player_id and t.is_payable_now and 0 < t.clause_amount <= budget
        }
        clause_forms = form_mod.fetch_player_forms(
            client, league_id, payable_ids, last_n=clauses_cfg.get("recent_form_jornadas", 5)
        )

    decisions = clauses_mod.decide_clausulazos(
        targets,
        budget=budget,
        target_player_names=set(clauses_cfg.get("target_players", [])),
        enabled_auto=clauses_cfg.get("enabled_auto", False),
        min_value_ratio=clauses_cfg.get("min_value_ratio", 5.0),
        min_budget_reserve=clauses_cfg.get("min_budget_reserve", 0),
        max_per_run=clauses_cfg.get("max_per_run", 1),
        form_by_id=clause_forms,
        recent_form_weight=clauses_cfg.get("recent_form_weight", 0.5),
        trend_index=trend_index,
        position_counts=position_counts,
        position_limits=position_limits,
    )

    for d in decisions:
        log.info(
            "Clausulazo sugerido: %s (de %s) por %s (%s)",
            d.player_name, d.owner_name, f"{d.amount:,}", d.reason,
        )
        if not dry_run:
            try:
                client.pay_buyout_clause(league_id, d.player_team_id, d.amount)
                log.info("Cláusula pagada: %s fichado.", d.player_name)
            except ApiError as e:
                log.error("Fallo al pagar la cláusula de %s: %s", d.player_name, e)


def get_position_limits(cfg: dict) -> Optional[dict[int, int]]:
    """Tope de jugadores por posición para pujas y clausulazos automáticos
    (`squad_balance` en config.json). None desactiva el equilibrio (se
    puede pujar/clausular sin límite de posición, comportamiento previo a
    esto). Las claves llegan como string desde JSON; se convierten a int
    para que casen con `position_id`."""
    balance_cfg = cfg.get("squad_balance", {})
    if not balance_cfg.get("enabled", True):
        return None
    limits = balance_cfg.get("position_limits")
    if not limits:
        return dict(DEFAULT_POSITION_LIMITS)
    return {int(k): v for k, v in limits.items()}


def apply_pre_matchday_boost(cfg: dict, client: FantasyClient) -> None:
    """Los días justo antes de que cierre la ventana de la jornada actual
    (`schedule.days_until_closing`, campo `closingWeekDate` de la API —
    coincide con cuando arranca la siguiente) son la última oportunidad de
    arreglar una plantilla floja antes de que toque jugar con ella. Si
    `safety.pre_matchday_boost.enabled` está activo y estamos dentro de esa
    ventana, sobrescribe en memoria (no toca config.json) los umbrales de
    `market`/`clauses` con los valores de `overrides` — más agresivos que
    los de siempre. Fuera de esa ventana no hace nada: la agresividad
    normal es la de config.json tal cual."""
    boost_cfg = cfg.get("safety", {}).get("pre_matchday_boost", {})
    if not boost_cfg.get("enabled"):
        return

    days_before = boost_cfg.get("days_before_closing", 1)
    days_left = schedule_mod.days_until_closing(client)
    if days_left is None or not (0 <= days_left <= days_before):
        return

    overrides = boost_cfg.get("overrides", {})
    for section in ("market", "clauses"):
        section_overrides = overrides.get(section, {})
        if section_overrides:
            cfg.setdefault(section, {}).update(section_overrides)

    log.info(
        "Empujón pre-jornada ACTIVO: quedan %s día(s) para que cierre la ventana actual. "
        "Umbrales de mercado/clausulazos más agresivos solo por hoy (config.json no se modifica). "
        "Desactivable con safety.pre_matchday_boost.enabled=false.",
        days_left,
    )


def load_trend_index(cfg: dict):
    """Descarga/lee de caché las tendencias reales de precio de
    futbolfantasy.com si `market_trends.enabled` está activo en config.json.
    Nunca deja que un fallo de esta web de terceros (caída, cambio de HTML,
    timeout...) tumbe el resto del bot: si algo va mal, se loguea y se
    sigue sin datos de tendencia (equivalente a tenerlo desactivado)."""
    trends_cfg = cfg.get("market_trends", {})
    if not trends_cfg.get("enabled"):
        return None
    try:
        from pathlib import Path as _Path
        cache_path = _Path(trends_cfg.get("cache_path") or market_trends_mod.DEFAULT_CACHE_PATH)
        ttl_seconds = int(trends_cfg.get("cache_ttl_hours", 24) * 3600)
        index = market_trends_mod.get_market_trend_index(cache_path=cache_path, ttl_seconds=ttl_seconds)
        log.info("Tendencias de mercado (futbolfantasy.com) cargadas: %d jugadores.", len(index.by_full_key))
        return index
    except Exception as e:
        log.warning("No se pudieron obtener las tendencias de mercado de futbolfantasy.com (%s); "
                    "se sigue sin ese dato, como si market_trends.enabled=false.", e)
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.json", help="Ruta al fichero de configuración")
    parser.add_argument("--dump-roster", action="store_true", help="Solo imprime el JSON crudo de tu plantilla y sale")
    parser.add_argument("--dump-market", action="store_true", help="Solo imprime el JSON crudo del mercado y sale")
    parser.add_argument(
        "--dump-clauses", action="store_true",
        help="Solo imprime las cláusulas de rescisión de la liga (rivales) y sale",
    )
    parser.add_argument(
        "--dump-trends", action="store_true",
        help="Solo descarga/parsea las tendencias de mercado de futbolfantasy.com y sale (no requiere login)",
    )
    args = parser.parse_args()

    if args.dump_trends:
        try:
            index = market_trends_mod.get_market_trend_index(force_refresh=True)
        except Exception as e:
            log.error("Fallo al descargar/parsear futbolfantasy.com: %s", e)
            return 1
        sample = sorted(index.by_full_key.values(), key=lambda t: t.change_pct_1d)
        print(f"Total jugadores parseados: {len(sample)}")
        print("--- bajando más ---")
        for t in sample[:5]:
            print(f"  {t.name} ({t.position}, {t.team}): {t.change_pct_1d:.1f}% ({t.change_1d:,.0f})")
        print("--- subiendo más ---")
        for t in reversed(sample[-5:]):
            print(f"  {t.name} ({t.position}, {t.team}): {t.change_pct_1d:.1f}% ({t.change_1d:,.0f})")
        return 0

    if not Path(args.config).exists():
        log.error("No existe %s. Copia config.example.json a config.json y rellénalo.", args.config)
        return 1

    cfg = load_config(args.config)
    dry_run = bool(cfg.get("dry_run", True))
    if dry_run:
        log.info("Modo DRY RUN activo: no se realizará ninguna acción real sobre tu cuenta.")

    try:
        session = auth.login(cfg["email"], cfg["password"])
    except auth.AuthError as e:
        log.error("No se pudo iniciar sesión: %s", e)
        return 1

    client = FantasyClient(session)

    league_id = cfg.get("league_id")
    team_id = cfg.get("team_id")
    if not league_id or not team_id:
        league_id, team_id = discover_league_and_team(client)
        log.info(
            "Copia estos valores a config.json para no tener que redescubrirlos: "
            "\"league_id\": \"%s\", \"team_id\": \"%s\"",
            league_id, team_id,
        )

    if args.dump_market:
        run_market(client, cfg, league_id, team_id, dry_run=True, dump_only=True)
        return 0

    if args.dump_clauses:
        run_clauses(client, cfg, league_id, team_id, dry_run=True, dump_only=True)
        return 0

    if cfg.get("lineup", {}).get("enabled", True) or args.dump_roster:
        run_lineup(client, cfg, league_id, team_id, dry_run=dry_run, dump_only=args.dump_roster)
    if args.dump_roster:
        return 0

    trend_index = load_trend_index(cfg)
    position_limits = get_position_limits(cfg)

    safety_cfg = cfg.get("safety", {})
    if safety_cfg.get("pause_trading_on_matchday_start", True):
        opening_today = schedule_mod.is_matchday_opening_today(client)
        if opening_today is not False:
            reason = (
                "hoy abre la jornada actual"
                if opening_today
                else "no se ha podido confirmar que hoy NO sea el día de apertura de la jornada (por precaución, se trata igual)"
            )
            log.info(
                "Mercado y clausulazos EN PAUSA hoy (%s): solo se toca la alineación. "
                "Vuelve a la normalidad automáticamente al día siguiente. "
                "Desactivable con safety.pause_trading_on_matchday_start=false.",
                reason,
            )
            return 0

    apply_pre_matchday_boost(cfg, client)

    position_counts = run_market(
        client, cfg, league_id, team_id, dry_run=dry_run, dump_only=False,
        trend_index=trend_index, position_limits=position_limits,
    )
    run_clauses(
        client, cfg, league_id, team_id, dry_run=dry_run, dump_only=False,
        trend_index=trend_index, position_limits=position_limits, position_counts=position_counts,
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
