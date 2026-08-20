# Bot LaLiga Fantasy

Automatiza tu equipo de LaLiga Fantasy: cada vez que se ejecuta, calcula y
pone tu mejor alineación posible y, si lo activas, hace pujas/ventas sencillas
en el mercado.

## ⚠️ Léeme antes de usarlo

- **No es una herramienta oficial.** LaLiga Fantasy no publica una API para
  desarrolladores. Este bot reproduce el flujo de login y las llamadas que
  usa la propia app, tal y como las han documentado proyectos open-source de
  la comunidad (p. ej. [Externoak/LaLigaApp](https://github.com/Externoak/LaLigaApp)).
  Puede dejar de funcionar sin aviso si LaLiga cambia su backend.
- **Riesgo de cuenta.** Las condiciones de uso de LaLiga Fantasy no mencionan
  explícitamente bots o scripts, pero sí prohíben "técnicas o acciones
  contrarias al uso correcto y funcionamiento normal del juego". Usar este
  bot es una zona gris: en teoría LaLiga podría, a su criterio, suspender una
  cuenta que detecte como automatizada. Úsalo bajo tu responsabilidad.
- **Tu contraseña.** El bot necesita tu email y contraseña reales para
  iniciar sesión (no hay API pública con tokens de aplicación). Si lo vas a
  programar para que corra solo, esa contraseña va a quedar guardada en
  algún sitio (tu ordenador, un servidor, o la tarea programada que uses) —
  ver la sección "Programarlo para que corra solo" para las opciones y sus
  implicaciones de seguridad.
- **Partes poco probadas.** El login, la detección de liga/equipo y el
  cálculo de alineación (lectura) ya se han confirmado funcionando contra
  una cuenta real. Lo que sigue sin verificar es todo lo que *escribe* en
  tu cuenta más allá de la alineación básica (pujas, ventas, clausulazos,
  y el campo `captain` — ver nota debajo). **Ejecuta siempre primero en
  modo `dry_run` (activado por defecto)** y revisa que lo que propone tiene
  sentido antes de desactivarlo.
- **El capitán no está verificado en escritura.** El bot marca capitán
  (`lineup.assign_captain`, activado por defecto) al titular con más
  puntos esperados. El nombre del campo (`captain`) se ha deducido leyendo
  la respuesta real de `GET .../lineup` de una cuenta, pero ningún
  proyecto de referencia reconstruye el envío (`PUT`) de ese campo, así
  que es la mejor hipótesis, no un hecho confirmado. Tras el primer envío
  con `dry_run=false`, comprueba en la app oficial que el capitán se haya
  aplicado de verdad; si no, pon `lineup.assign_captain: false`.
- **El entrenador (modo Prime) no está implementado.** Ni la API oficial
  documentada por la comunidad ni LaLigaApp cubren cómo fichar o alinear
  un entrenador — no hay ninguna fuente fiable de la que partir, así que
  de momento el bot no lo toca. Si te interesa, dímelo y lo reconstruimos
  capturando la petición real desde las herramientas de desarrollador del
  navegador mientras lo haces una vez en la web oficial.
- **`market_trends` scrapea una web ajena a LaLiga.** Si activas ese módulo
  (desactivado por defecto), el bot descarga y parsea el HTML de
  futbolfantasy.com para saber si el precio de un jugador está subiendo o
  bajando de verdad — un tipo de riesgo distinto al resto del bot, porque
  ahí no estás usando tu propia cuenta sino el contenido de un tercero.
  Puede ir contra las condiciones de uso de esa web y puede romperse sin
  aviso si cambian su HTML. Se cachea en disco para minimizar el tráfico
  hacia ellos (ver `market_trends.cache_ttl_hours`).

## Qué hace

1. Inicia sesión con tu email/contraseña.
2. Detecta automáticamente tu liga y tu equipo (o usa los que pongas en
   `config.json`).
3. **Alineación:** mira todos los jugadores de tu plantilla, descarta (por
   defecto) a los lesionados/sancionados, prueba todas las formaciones
   posibles (4-3-3, 4-4-2, 3-5-2...) y elige la que sume más puntos, con la
   condición de que siempre haya al menos `lineup.min_strikers` delanteros
   (2 por defecto) — son quienes más puntos dan si marcan, así que no se
   deja nunca la delantera reducida a 1 aunque otra formación sumase más
   puntos esperados sobre el papel.
   También marca como **capitán** (puntos x2) al titular con más puntos
   esperados (`lineup.assign_captain`, activado por defecto — ver nota de
   riesgo abajo).
4. **Mercado (opcional, desactivado por defecto):**
   - Puja por jugadores del mercado con mejor ratio puntos/precio que un
     umbral que tú configuras, sin superar tu presupuesto. La puja real no
     es el precio de salida a pelo — con tantos managers compitiendo por
     el mismo chollo casi nunca se gana así — sino ese precio más un
     sobreprecio que escala con lo bueno que sea el ratio
     (`market.base_overbid_pct` / `market.max_overbid_pct`).
   - Pone en venta al peor jugador (por puntos) de cada posición — pero
     solo cuando de verdad desentona: por defecto
     (`market.min_ratio_gap_to_sell_worst`, 0.4 = 40%) se exige que su
     ratio puntos/valor se quede muy por detrás del mejor que tengas en
     esa posición (sea titular o no) antes de marcarlo para vender. Así se
     renueva siempre al eslabón más débil de cada posición, sin vender a
     un suplente decente solo por ser técnicamente "el peor de 2".
   - **Acepta ofertas recibidas:** poner un jugador en venta no lo vende
     solo — otros managers pujan por él y alguien tiene que aceptar. Cada
     ejecución revisa tus jugadores ya puestos en venta y, si tienen
     ofertas esperando respuesta, acepta siempre la más alta (sin umbral
     mínimo, tal cual se pidió). Esto pasa siempre que `market.enabled_sell`
     esté activo, sin necesidad de otra opción.
   - **Equilibrio de plantilla** (`squad_balance`, activado por defecto):
     ni las pujas ni el modo automático de clausulazos comprarán más
     jugadores de una posición que ya esté en su tope
     (`squad_balance.position_limits`), aunque tenga mejor ratio
     puntos/precio que las demás — para no acabar, por ejemplo, con 8
     defensas y 0 delanteros. No afecta a `clauses.target_players`: esos
     son decisiones tuyas explícitas y siempre se respetan.
5. **Clausulazos (opcional, desactivado por defecto):** ficha jugadores de
   otros equipos de tu liga pagando su cláusula de rescisión.
   - Modo dirigido: pones nombres de jugadores concretos en
     `clauses.target_players` y el bot los ficha en cuanto su cláusula esté
     desbloqueada y tengas presupuesto.
   - Modo automático (opt-in, `clauses.enabled_auto`): además rastrea TODAS
     las cláusulas desbloqueadas de la liga y paga las que tengan buen ratio
     puntos/precio.
   - Nunca paga cláusulas bloqueadas ni supera tu presupuesto disponible.
6. **Forma reciente y plusvalía (opcional, desactivado por defecto):** el
   bot puede ir más allá de los puntos acumulados de temporada, usando solo
   datos de la API oficial de LaLiga (nada de scraping de terceros):
   - **Alineación** (`lineup.recent_form_weight`): pondera la media de
     puntos de las últimas jornadas de cada jugador, no solo el acumulado,
     para priorizar a quien está en racha ahora — que es lo que de verdad
     importa para ganar la próxima jornada.
   - **Ventas por plusvalía** (`market.min_gain_pct_to_sell`): además del
     peor suplente por posición, sugiere vender a cualquier suplente cuyo
     valor de mercado haya subido mucho desde que lo fichaste (usa
     `purchasePrice`, un dato que ya viene gratis en tu plantilla), para
     asegurar la ganancia y hacer crecer tu patrimonio en vez de esperar a
     que ese jugador deje de ser útil.
   - **Pujas y clausulazos con forma reciente** (`market.use_recent_form`,
     `clauses.use_recent_form`): usan la forma reciente en vez del
     acumulado de temporada para detectar chollos (jugadores en racha con
     pocos puntos acumulados todavía) y avisar cuando un suplente con
     plusvalía además está de capa caída (más urgencia para venderlo).

   "Plusvalía" y "forma reciente" son aproximaciones basadas en rendimiento
   y en lo que pagaste, no en el precio real de mercado jornada a jornada
   (la API oficial no expone ese histórico). Para eso está el siguiente
   punto.
7. **Tendencia real de precio (opcional, desactivado por defecto,
   `market_trends.enabled`):** en vez de aproximar con puntos o con lo que
   pagaste, obtiene el dato real de subida/bajada de valor de mercado
   haciendo scraping de futbolfantasy.com (mismo método que usa
   [Externoak/LaLigaApp](https://github.com/Externoak/LaLigaApp)). Con esto
   activado:
   - **Ventas** (`market.min_price_drop_pct_to_sell`): marca como venta a
     cualquier suplente cuyo valor esté cayendo de verdad más de X%, la
     señal más fiable de "jugador hinchado" que puede dar el bot — no
     depende de lo que pagaste ni de una aproximación por puntos.
   - **Pujas y clausulazos**: si detecta que un candidato está subiendo de
     precio de verdad ahora mismo, lo añade al motivo de la sugerencia.
   - El emparejamiento entre el nombre de la API de LaLiga y el de
     futbolfantasy.com es una versión simplificada del matcher de
     LaLigaApp; si es ambiguo (mismo nombre y posición en dos equipos, sin
     forma de desambiguar), no arriesga una coincidencia falsa: no aplica
     ninguna señal para ese jugador.
8. **Pausa de seguridad el día que abre la jornada**
   (`safety.pause_trading_on_matchday_start`, activado por defecto):
   pensado para un bot que se ejecuta todos los días. El día que abre la
   jornada actual (usa `openingWeekDate` de la API, confirmado contra una
   cuenta real), el bot **solo alinea** — no pone en venta, no puja, no
   paga cláusulas. Al día siguiente vuelve a operar con normalidad. Si por
   lo que sea no se puede determinar la fecha, se trata igual que si hoy
   fuera el día de apertura (por precaución, nunca al revés).

   **Regla real descubierta el 2026-08-20 (no documentada en ningún sitio
   hasta ahora):** la propia API de LaLiga **rechaza pagar cualquier
   cláusula si hay un partido empezando en menos de 24h**
   (`errorCode: '030.01.17'`, HTTP 400 — "It's not allowed to pay the
   buyout clause if a new fixture is starting in less that one day"). Es
   decir, los clausulazos están bloqueados en una ventana AÚN MÁS estricta
   que la de esta pausa de seguridad. El bot ya lo tolera sin romperse
   (`ApiError` capturado y logueado como fallo normal), pero si ves varios
   "Fallo al pagar la cláusula" seguidos con ese `errorCode` cerca de un
   partido, es justo esto — no un bug, y no hace falta reintentarlo hasta
   que pase esa ventana de 24h.

## Instalación

```bash
cd laliga_fantasy_bot
pip install -r requirements.txt
cp config.example.json config.json
```

Edita `config.json`:
- `email` / `password`: tu cuenta de LaLiga Fantasy.
- Deja `league_id` y `team_id` en `null` la primera vez — el bot los
  detecta solo y te los imprime en el log para que los copies y evitar
  tener que redescubrirlos cada vez.
- `dry_run: true` (por defecto): el bot solo imprime lo que haría, no toca
  tu cuenta.

## Primer uso (recomendado)

```bash
python main.py --config config.json --dump-roster
```

Esto imprime el JSON crudo de tu plantilla. Como no he podido validar el
formato exacto contra una cuenta real, si `lineup.py` no consigue leer
correctamente tus jugadores (roster vacío, puntos a 0 para todos, etc.),
compara ese JSON con los comentarios de `normalize_roster()` en `lineup.py`
y ajusta los nombres de campo que correspondan — normalmente son pocas
líneas.

Con eso resuelto, ejecuta en modo normal (sigue en dry_run):

```bash
python main.py --config config.json
```

Revisa la alineación que propone. Cuando confíes en el resultado, pon
`"dry_run": false` en `config.json` para que empiece a aplicar cambios de
verdad.

Para el mercado, actívalo primero solo para depurar:

```bash
python main.py --config config.json --dump-market
```

y ajusta `market.enabled` / `enabled_bids` / `enabled_sell` en
`config.json` cuando el formato encaje. Te recomiendo dejar el mercado en
modo solo-lectura (dry_run) más tiempo que la alineación, porque mueve tu
presupuesto virtual y es la parte menos probada del bot.

Para clausulazos, primero mira qué cláusulas hay en tu liga (rivales,
excluye tu propio equipo):

```bash
python main.py --config config.json --dump-clauses
```

Cada entrada indica el jugador, su dueño, el importe exacto de la cláusula
y si está bloqueada ahora mismo (`is_locked`). Rellena
`clauses.target_players` con los nombres que te interesen, o activa
`clauses.enabled_auto` si además quieres que rastree toda la liga por
ratio puntos/precio. Igual que con el mercado: dry_run primero, y ten en
cuenta que fichar así el jugador de otro manager de tu liga sin avisar
puede sentar mal — úsalo con criterio.

Para la tendencia real de precio (scraping de futbolfantasy.com), pruébala
suelta primero — no necesita login ni config.json:

```bash
python main.py --dump-trends
```

Si ves un listado de jugadores subiendo/bajando de precio, el scraping
funciona. Activa entonces `market_trends.enabled: true` en `config.json` y,
si quieres que afecte a las ventas, pon un valor en
`market.min_price_drop_pct_to_sell` (p. ej. `3.0` para marcar como venta
cualquier suplente cayendo más de un 3%).

## Programarlo para que corra solo

Necesitas ejecutar `python main.py` poco antes de que cierre el mercado de
alineaciones de cada jornada (normalmente unas horas antes del primer
partido). Tienes dos formas razonables de hacerlo:

### Opción A — en tu propio ordenador o un servidor tuyo (recomendada)

Es la más segura: tu contraseña nunca sale de una máquina que controlas tú.

- **Linux/Mac:** añade una entrada de `cron`, por ejemplo todos los viernes
  a las 20:00:
  ```
  0 20 * * 5 cd /ruta/a/laliga_fantasy_bot && /usr/bin/python3 main.py --config config.json >> bot.log 2>&1
  ```
- **Windows:** usa el "Programador de tareas" para lanzar
  `python main.py --config config.json` con la periodicidad que quieras.
- Si tienes un Raspberry Pi, NAS o VPS que esté siempre encendido, es el
  sitio ideal para dejarlo corriendo.

### Opción B — como tarea programada dentro de esta sesión de Claude

Puedo crear una tarea programada que, cada semana, arranque una sesión
nueva, reconstruya este script y lo ejecute con tus credenciales. La
limitación importante es que **cada ejecución es una sesión nueva y
efímera**, así que tu email y contraseña tendrían que quedar guardados en
texto plano dentro de la propia tarea programada (no hay ningún gestor de
secretos disponible aquí) para que cada ejecución pueda volver a iniciar
sesión.

Si prefieres esta opción pese a esa limitación, dime y la configuro; solo
necesito que me confirmes explícitamente que quieres que tu contraseña se
guarde así antes de crearla.

## Estructura del proyecto

- `auth.py` — login OAuth2 (password grant) contra LaLiga.
- `api_client.py` — llamadas HTTP a la API no oficial (alineación, mercado,
  pujas, ventas, cláusulas...).
- `lineup.py` — algoritmo que elige la mejor alineación posible.
- `market.py` — reglas simples de pujas/ventas, incluida la aceptación
  automática de la mejor oferta recibida por tus jugadores en venta.
- `clauses.py` — reglas simples de clausulazos (fichar jugadores de rivales
  pagando su cláusula).
- `form.py` — cálculo de forma reciente de un jugador a partir de su
  histórico de puntos por jornada (solo API oficial, sin scraping externo).
- `market_trends.py` — scraping y parseo de futbolfantasy.com para obtener
  la tendencia real de valor de mercado, con caché en disco.
- `schedule.py` — detecta si hoy es el día en que abre la jornada actual
  (para pausar mercado/clausulazos ese día, ver `safety` en config.json).
- `main.py` — script principal (CLI).
- `config.example.json` — plantilla de configuración.

## Ajustar la estrategia

- Alineación: cambia `lineup.avoid_injured_suspended` / `lineup.min_strikers`
  en `config.json`, o edita `pick_best_lineup()` en `lineup.py` si quieres
  una lógica distinta (por ejemplo, ponderar la forma reciente en vez de
  los puntos totales).
- Mercado: los umbrales están en `config.json` (`market.min_value_ratio`,
  `market.min_budget_reserve`, `market.base_overbid_pct` /
  `max_overbid_pct`, etc.). La lógica en sí vive en
  `decide_bids()` / `decide_sales()` en `market.py` — está pensada para que
  la sustituyas fácilmente por tus propias reglas.
- Clausulazos: `clauses.target_players` / `clauses.enabled_auto` /
  `clauses.min_value_ratio` en `config.json`. Lógica en
  `decide_clausulazos()` en `clauses.py`. El endpoint de pago
  (`/buyout/{playerTeamId}/pay`) se ha reconstruido a partir de LaLigaApp
  igual que el resto de la API, pero sin poder probarlo contra una cuenta
  real — revisa bien con `--dump-clauses` y `dry_run` antes de confiar en
  él.
- Tendencia real de precio: `market_trends.enabled` /
  `market_trends.cache_ttl_hours` y `market.min_price_drop_pct_to_sell` en
  `config.json`. Parseo en `market_trends.py` (`parse_market_html()` /
  `MarketTrendIndex`). Si futbolfantasy.com cambia su HTML y el scraping
  empieza a devolver 0 jugadores, `--dump-trends` es la forma más rápida de
  comprobarlo sin tocar el resto del bot.
