"""
Scraping de futbolfantasy.com para obtener el histórico REAL de subida/bajada
de valor de mercado de cada jugador — el dato que la API oficial de LaLiga no
expone (ver form.py para la alternativa basada solo en rendimiento).

Esto es un tipo de riesgo distinto al resto del bot: aquí no reproducimos el
login/API de tu propia cuenta de LaLiga, sino que descargamos y parseamos el
HTML de una web de terceros ajena tanto a ti como a LaLiga. Tenlo en cuenta:

  - Puede ir contra las condiciones de uso de esa web.
  - Puede romperse sin aviso si cambian su HTML — el parseo (basado en los
    atributos `data-nombre`/`data-valor`/`data-diferencia1`/... de cada
    bloque `class="elemento_jugador"`) se ha reconstruido a partir del
    mismo método que usa el proyecto open-source Externoak/LaLigaApp.
  - Genera tráfico hacia un sitio que no controlas: por eso el resultado se
    cachea en disco (`cache_ttl_hours` en config, 24h por defecto) y como
    mucho se descarga una vez por ventana de caché, nunca una vez por
    ejecución del bot.

Desactivado por defecto (`market_trends.enabled` en config.json).

El emparejamiento nombre-jugador entre la API de LaLiga y esta web es una
versión simplificada del matcher de LaLigaApp (que tiene ~1000 líneas con
tablas de abreviaturas y niveles de fuzzy-matching): aquí se hace por
nombre+posición+equipo normalizados, con fallback a apellido+posición y
desambiguación por equipo si hay varios candidatos. Si no hay un candidato
inequívoco, no se arriesga una coincidencia falsa: se devuelve None.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests

MARKET_TRENDS_URL = "https://www.futbolfantasy.com/analytics/laliga-fantasy/mercado"
DEFAULT_CACHE_PATH = Path(__file__).parent / ".market_trends_cache.json"
DEFAULT_CACHE_TTL_SECONDS = 24 * 60 * 60

POSITION_NAMES = {1: "portero", 2: "defensa", 3: "mediocampista", 4: "delantero"}
POSITION_NORMALIZATION = {
    "portero": "portero",
    "defensa": "defensa",
    "mediocampista": "mediocampista",
    "centrocampista": "mediocampista",
    "delantero": "delantero",
}

_TEAM_PREFIXES = re.compile(r"^(real|club|cf|fc|cd|ud|sd|rcd|rc|ca)\s+")
_TEAM_SUFFIXES = re.compile(r"\s+(cf|fc)$")

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.8,en-US;q=0.5,en;q=0.3",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}


@dataclass
class MarketTrend:
    name: str
    position: str
    team: str
    value: int
    change_1d: float  # variación reciente en euros (positiva = sube de precio)
    change_pct_1d: float

    @property
    def is_rising(self) -> bool:
        return self.change_1d > 0

    @property
    def is_falling(self) -> bool:
        return self.change_1d < 0


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text)
    return "".join(c for c in normalized if unicodedata.category(c) != "Mn")


def normalize_player_name(name: str) -> str:
    if not name:
        return ""
    text = _strip_accents(name).lower()
    text = re.sub(r"[''`´]", "", text)
    text = re.sub(r"[-_./\\]+", " ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_team_name(team: str) -> str:
    if not team:
        return ""
    text = _strip_accents(team).lower().strip()
    text = re.sub(r"\s+", " ", text)
    text = _TEAM_PREFIXES.sub("", text)
    text = _TEAM_SUFFIXES.sub("", text)
    text = text.replace("athletic club", "athletic")
    text = text.replace("real sociedad", "sociedad")
    text = text.replace("atletico madrid", "atletico")
    text = text.replace("rayo vallecano", "rayo")
    return text


def extract_main_surname(full_name: str) -> str:
    parts = [p for p in full_name.split(" ") if p]
    if not parts:
        return full_name
    if len(parts) == 1:
        return parts[0]
    if len(parts[0]) == 1:  # inicial, p.ej. "K Mbappe"
        return " ".join(parts[1:])
    return parts[-1]


def _attr(block: str, name: str) -> Optional[str]:
    m = re.search(rf'{re.escape(name)}="([^"]*)"', block)
    return m.group(1) if m else None


def _extract_team_mapping(html_text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    select_match = re.search(r'<select[^>]*name="equipo"[^>]*>([\s\S]*?)</select>', html_text)
    if not select_match:
        return mapping
    for option in re.finditer(r'<option[^>]*value="(\d+)"[^>]*>([^<]+)</option>', select_match.group(1)):
        team_id, team_name = option.group(1), option.group(2).strip()
        if team_id != "0":
            mapping[team_id] = team_name
    return mapping


def parse_market_html(html_text: str) -> list[MarketTrend]:
    """Traduce el HTML de futbolfantasy.com en una lista de MarketTrend.
    Tolerante: cualquier bloque que no traiga los atributos esperados se
    salta en vez de romper el resto del parseo."""
    team_mapping = _extract_team_mapping(html_text)
    trends: list[MarketTrend] = []

    for block in html_text.split('class="elemento_jugador')[1:]:
        nombre = _attr(block, "data-nombre")
        posicion = _attr(block, "data-posicion")
        valor = _attr(block, "data-valor")
        diferencia1 = _attr(block, "data-diferencia1")
        diferencia_pct1 = _attr(block, "data-diferencia-pct1")
        equipo_id = _attr(block, "data-equipo")

        if not (nombre and posicion and valor and diferencia1 and diferencia_pct1):
            continue
        try:
            valor_num = int(valor)
            diferencia_num = float(diferencia1)
            pct_num = float(diferencia_pct1)
        except ValueError:
            continue

        team_name = team_mapping.get(equipo_id, "LaLiga") if equipo_id else "LaLiga"
        norm_pos = POSITION_NORMALIZATION.get(posicion.lower().strip(), posicion.lower().strip())

        trends.append(MarketTrend(
            name=normalize_player_name(nombre),
            position=norm_pos,
            team=normalize_team_name(team_name),
            value=valor_num,
            change_1d=diferencia_num,
            change_pct_1d=pct_num,
        ))
    return trends


def fetch_market_html(timeout: int = 15) -> str:
    resp = requests.get(MARKET_TRENDS_URL, headers=DEFAULT_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.text


class MarketTrendIndex:
    """Índices en memoria sobre la lista de MarketTrend para resolver
    "¿este jugador de mi liga tiene tendencia real de precio?" sin recorrer
    la lista entera en cada consulta."""

    def __init__(self, trends: list[MarketTrend]):
        self.by_full_key: dict[str, MarketTrend] = {}
        self.by_name_pos: dict[str, list[MarketTrend]] = defaultdict(list)
        self.by_surname_pos: dict[str, list[MarketTrend]] = defaultdict(list)
        for t in trends:
            self.by_full_key[f"{t.name}|{t.position}|{t.team}"] = t
            self.by_name_pos[f"{t.name}|{t.position}"].append(t)
            self.by_surname_pos[f"{extract_main_surname(t.name)}|{t.position}"].append(t)

    def find(
        self, player_name: str, position_id: Optional[int] = None, team_name: Optional[str] = None
    ) -> Optional[MarketTrend]:
        norm_name = normalize_player_name(player_name)
        norm_pos = POSITION_NAMES.get(position_id) if position_id else None
        norm_team = normalize_team_name(team_name) if team_name else None

        if norm_pos and norm_team:
            hit = self.by_full_key.get(f"{norm_name}|{norm_pos}|{norm_team}")
            if hit:
                return hit

        if norm_pos:
            candidates = self.by_name_pos.get(f"{norm_name}|{norm_pos}", [])
            match = self._disambiguate(candidates, norm_team)
            if match:
                return match

            surname_candidates = self.by_surname_pos.get(f"{extract_main_surname(norm_name)}|{norm_pos}", [])
            match = self._disambiguate(surname_candidates, norm_team)
            if match:
                return match

        return None

    @staticmethod
    def _disambiguate(candidates: list[MarketTrend], norm_team: Optional[str]) -> Optional[MarketTrend]:
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1 and norm_team:
            for c in candidates:
                if c.team == norm_team:
                    return c
        return None  # ambiguo sin equipo para desambiguar: mejor no arriesgar


def _load_cache(cache_path: Path, ttl_seconds: int) -> Optional[list[MarketTrend]]:
    if not cache_path.exists():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if time.time() - payload.get("fetched_at", 0) > ttl_seconds:
        return None
    try:
        return [MarketTrend(**t) for t in payload["trends"]]
    except (KeyError, TypeError):
        return None


def _save_cache(cache_path: Path, trends: list[MarketTrend]) -> None:
    payload = {
        "fetched_at": time.time(),
        "trends": [t.__dict__ for t in trends],
    }
    try:
        cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # cache en disco es una optimización, no algo crítico


def get_market_trend_index(
    cache_path: Path = DEFAULT_CACHE_PATH,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    force_refresh: bool = False,
) -> MarketTrendIndex:
    """Punto de entrada principal: usa la caché en disco si está fresca, si
    no descarga y parsea futbolfantasy.com. Puede lanzar `requests`
    exceptions si la descarga falla y no había caché utilizable — el
    llamador (main.py) debe capturarlo y seguir sin datos de tendencia en
    vez de tumbar el resto del bot."""
    trends = None if force_refresh else _load_cache(cache_path, ttl_seconds)
    if trends is None:
        html = fetch_market_html()
        trends = parse_market_html(html)
        _save_cache(cache_path, trends)
    return MarketTrendIndex(trends)
