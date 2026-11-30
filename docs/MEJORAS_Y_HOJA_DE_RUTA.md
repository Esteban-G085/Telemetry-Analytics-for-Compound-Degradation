# Mejoras de claridad externa y hoja de ruta

Este documento sigue la **Fase 1** del plan de claridad externa, ejecutada en la
rama `feature/ui-claridad-externa`. El objetivo es que los resultados de
Telemetry Analytics se puedan entender, reproducir y citar sin reconstruir la
aplicación ni cambiar los algoritmos científicos.

## Principios de la fase

- La GUI y el backend siguen siendo PySide6, pyqtgraph y FastAPI.
- No se eliminan funcionalidades ni se rompen CSV, REST, WebSocket ni captura en vivo.
- No se modifican las etiquetas de entrenamiento ni las métricas para obtener mejores cifras.
- No se presenta una transformación visual como un cálculo científico.
- Los datos originales y los resultados publicados por el backend se conservan.
- El contrato REST existente sigue funcionando: las claves nuevas se añaden, no sustituyen.

## Bloques completados

### 1. Ablación individual y combinada de sensores

Antes la GUI copiaba un único MAE conjunto a todas las filas de sensores. Eso
hacía imposible distinguir "qué pasa si falla este sensor" de "qué pasa si fallan
varios a la vez".

Cambios:

- `analisis.sensores()` acepta `modo="combinado"` por defecto y `modo="individual"`.
- Se calcula **un único baseline temporal** con el mismo `tr`/`te` para todos los experimentos de una petición.
- En modo individual, cada sensor se evalúa en su propio re-entrenamiento; el MAE de una fila nunca se deriva de la evaluación conjunta.
- En modo combinado se mantiene el contrato histórico: `caidos`, `mae_base`, `mae`, `delta`, `columnas_quitadas`, etc.
- La respuesta nueva incluye `modo`, `baseline`, `resultados` y `error` por sensor. Las claves planas solo se rellenan en modo combinado.
- `POST /api/modelos/sensores` acepta `modo` con valores `combinado` o `individual`.
- `ApiClient.sensores(caidos=None, modo=None)` envía `modo` cuando se indica.
- La pestaña Robustez separa la selección de sensores, la tabla individual ordenada por subida del error, la gráfica de barras y una sección independiente para el resultado combinado.
- La interfaz advierte explícitamente que la subida del error mide sensibilidad del modelo a perder información, no causalidad ni importancia física.

Pruebas: `tests/test_api_modelos_extra.py` y `tests/test_gui.py`.

### 2. Resolución real de Welch

Antes `nperseg` podía ser el valor solicitado aunque la señal tuviera menos muestras, y la curva cruda se dibujaba con las frecuencias de la curva filtrada.

Cambios:

- `nperseg` en la respuesta de `espectro()` es el tamaño **efectivo** usado por Welch.
- `nperseg_solicitado` conserva el valor pedido por la GUI o `config.yaml`.
- Se añaden `n_muestras_limpio`, `delta_f`, `nperseg_crudo`, `n_muestras_crudo`, `delta_f_crudo` y `freqs_crudo`.
- Si una señal no tiene muestras suficientes, sus datos de PSD quedan a `null` en lugar de inventarse frecuencias.
- `CursorGrafico.establecer_datos(..., x_por_serie=...)` permite leer cada curva en su abscisa real. Es necesario cuando crudo y limpio usan ventanas distintas.
- La pestaña Espectro muestra la ventana efectiva, la solicitada y la resolución de cada curva. El cursor indica la frecuencia propia de la serie cuando difiere de la referencia.

No se modifican las frecuencias de las bandas para forzar resultados. No se cambia el filtro ni el cálculo de la PSD.

Pruebas: `tests/test_analisis_espectro.py`, `tests/test_coherencia_api.py`, `tests/test_api_rest.py` y `tests/test_gui.py`.

### 3. Coherencia de Predicción

Antes una sola curva mezclaba ajuste y evaluación, no se distinguía la procedencia de la referencia y las importancias no tenían explicación.

Cambios en el backend:

- `ridge_por_vuelta()` añade `laps_train`, `pred_train`, `n_laps_train` y `n_laps_test`.
- `kalman_por_vuelta()` añade conteos de entrenamiento y prueba.
- `_referencia()` añade `referencia_usada`, con valores `verdad_simulada` o `proxy`.
- Las respuestas incluyen `cobertura`, `error_caida` e `importancias` cuando el backend las calcula.

Cambios en la GUI:

- Ridge se dibuja con dos estilos: ajuste sobre entrenamiento y evaluación sobre prueba. Las métricas se calculan solo sobre la prueba.
- Kalman muestra `banda_inf` y `banda_sup` mediante `FillBetweenItem`, con la banda señalada como incertidumbre del filtro.
- La referencia se etiqueta como verdad simulada o proxy. El proxy se presenta como aproximación, no como medición directa del desgaste.
- La tabla incorpora MAE, RMSE, R², cobertura de bandas y error de caída. Los valores no disponibles se escriben como "No disponible", no como cero.
- La sección de importancias permite ordenar por magnitud, coeficientes positivos o negativos, distingue el signo con color y explica que un coeficiente no demuestra causalidad.
- Las vueltas de entrenamiento y prueba se muestran en la etiqueta de evaluación.

Pruebas: `tests/test_gui.py`, `tests/test_coherencia_api.py`, `tests/test_modelo.py`, `tests/test_evaluacion.py` y `tests/test_features.py`.

### 4. Tooltips de parámetros y semántica de Alpha

Cambios:

- `ETIQUETAS_PARAMETROS` usa el glosario `kalman_monotono` para la casilla de monotonía.
- `estado_alpha(config)` distingue candidatos de validación cruzada, alpha fijado en configuración y alpha aplicado al experimento.
- `parametros_desde_config()` ya no toma el primer elemento de una lista múltiple como alpha guardado.
- La tabla del Taller muestra "validación cruzada (n candidatos)" cuando procede.
- `Restablecer valores de fábrica` elimina los overrides y vuelve a `config.yaml`; no afecta a la sesión de datos.
- Alpha no se escribe en `config.yaml`: afecta al recálculo actual. Q, R y monotonía sí se guardan como overrides del modelo.
- El glosario incorpora R², cobertura, error de caída, Kalman monótono y restablecimiento de fábrica, y amplía la definición de alpha.

Pruebas: `tests/test_gui.py`.

## Contratos y compatibilidad

| Superficie | Cambio | Compatibilidad |
|---|---|---|
| `POST /api/modelos/sensores` | Nuevo campo opcional `modo`, con valor por defecto `combinado`. Respuesta con `modo`, `baseline` y `resultados`. | Las claves planas siguen presentes en modo combinado. |
| `GET /api/telemetria/espectro` | `nperseg` pasa a ser el valor efectivo. Se añaden `nperseg_solicitado` y metadatos por serie. | Las claves `freqs`, `psd_limpio_db` y `psd_crudo_db` conservan su significado. |
| `ApiClient.sensores()` | Nuevo argumento opcional `modo`. | Llamadas sin `modo` siguen funcionando. |
| `CursorGrafico.establecer_datos()` | Nuevo argumento opcional `x_por_serie`. | Las llamadas existentes no cambian. |
| Predicción | Nuevas claves de partición, referencia, cobertura e importancias. | Las claves anteriores (`pred`, `metricas`, etc.) siguen presentes. |

## Verificación

Comandos ejecutados desde la raíz del repositorio con `.venv\Scripts\python.exe`:

```bash
python -m pytest tests/test_gui.py -q
python -m pytest tests/test_api_modelos_extra.py tests/test_analisis_espectro.py tests/test_api_rest.py tests/test_coherencia_api.py tests/test_modelo.py tests/test_evaluacion.py tests/test_features.py tests/test_gui.py -q
python -m pytest -q
```

Resultados:

- GUI: `43 passed`.
- Conjunto parcial de Fase 1: `104 passed`.
- Suite completa: `199 passed`.

Se corrigió durante la fase el fallo del gráfico horizontal de importancias: pyqtgraph no acepta una lista de colores en `brush` de `BarGraphItem`, así que se dibuja un grupo de barras por signo con un `QBrush` válido.

## Fase 2: coherencia de la captura en vivo y de la documentación

La Fase 1 no tocó la adquisición. Esta fase tampoco cambia los cálculos: pone
los planes y el checklist al día con lo que el código ya hace, y fija con una
prueba que los diagnósticos de la captura llegan al estado expuesto por la API.

### Ya implementado (verificado contra el código)

- El logger registra la fila **cruda** (`Fuente.suscribir_crudo`) con
  `packetId`, `grip_*` y `degradacion`; no escribe `_verdad.csv` (A1/A5/D7).
- La decimación usa `timestamp_s` reales, el filtro arranca con `sosfilt_zi` y
  el Welch interpola huecos internos (A2/B7/B9).
- `FuenteVivo` cuenta los `packetId` salteados y mide `fs_medida`;
  `VivoSesion.estado()` expone ambos junto con `errores_subs`, y la pestaña
  En vivo los muestra (B2/B3). Antes solo se comprobaba que las claves
  existieran y valieran cero; ahora una prueba fija que los valores no nulos
  de fuente y bus llegan al estado (`test_estado_refleja_diagnostico_no_cero`).
- Los suscriptores están protegidos, el CSV se crea perezosamente y el logger
  ignora escrituras tardías (B3/B6/B11).
- Sin grip utilizable la degradación queda en `NaN` con modo `none`: se retiró
  la afirmación de fallback al proxy (A3/D11).
- `config.yaml` fija `vivo.ventana_s = 2.0`, igual que el batch (A6), y README
  aclara que Ridge no interviene en vivo (A4). El plan 1 ya describe F3 con
  `tyreWear` (A7) y `ritmo_hz` queda documentado como interruptor (A8).

### Sigue pendiente tras la Fase 4

- **C:** validación con datos reales de AC. El usuario la ejecuta al final, con
  todas las mejoras cerradas; no se sustituye por más simulación.

### Contratos y compatibilidad

No hay cambios de API ni de algoritmos. `GET /api/vivo/estado` ya incluía las
claves de diagnóstico; solo se añade una prueba de regresión. El detalle
casilla por casilla está en
[`docs/revision_telemetry_analytics.md`](revision_telemetry_analytics.md) y las
decisiones corregidas en [`docs/plan_etapa3.md`](plan_etapa3.md).

### Verificación añadida

```bash
python -m pytest tests/test_vivo_api.py -q
python -m pytest -q
```

Resultados: `11 passed` en el módulo en vivo y `200 passed` en la suite
completa. La GUI sigue con 43 tests de humo; el total de Fase 1 (199) más la
nueva prueba de diagnóstico da 200.

---

## Fase 3: pico robusto y reiniciable (B1)

A diferencia de las dos fases anteriores, esta etapa **sí cambia un cálculo**.
Sustituye el máximo global de grip por un P95 calibrado y añade el reinicio por
stint. Es una corrección de la degradación estimada en vivo, no un ajuste para
mejorar métricas: no se tocan etiquetas, modelos ni contratos REST/WS.

- El pico es el percentil 95 de las muestras válidas acumuladas durante las
  primeras 5 vueltas del stint (o hasta 20000 muestras) y se congela después.
  Un valor espurio aislado ya no fija la degradación de toda la sesión.
- Se recalibra cuando la vuelta retrocede (nueva sesión, B10) o cuando la mediana
  de grip de la vuelta cerrada supera el pico en más de un 2 %. AC no publica el
  compuesto, así que esa subida sostenida es la señal observable del cambio de
  neumáticos.
- `estado()` expone `pico_grip` y `pico_fase` (`sin_grip` / `calibrando` /
  `fijado`). Sin grip la degradación sigue en `NaN` con modo `none` (D11).
- Cuatro pruebas nuevas en `tests/test_motor_vivo.py`: spike aislado, congelación
  tras 5 vueltas, reinicio por neumáticos y reinicio por retroceso de vuelta.

Verificación: `16 passed` en `tests/test_motor_vivo.py` y `204 passed` en la
suite completa (200 de la Fase 2 más 4 pruebas nuevas). `compileall` y
`git diff --check` sin errores.

Los valores de degradación en vivo difieren de los de la Fase 2; esa diferencia
es el efecto esperado de la corrección. `docs/revision_telemetry_analytics.md`
mantiene el detalle casilla por casilla y `docs/plan_etapa3.md` la decisión D6.

---

## Fase 4: Kalman en vivo incremental y por rueda (B4/B5)

Cierra las mejoras de código del roadmap. No se toca el Kalman **batch** ni sus
métricas: `KalmanDegradacion.paso` ya existía y aquí solo se usa desde el motor.

- El filtro avanza **un paso por vuelta cerrada**; `estado()` ya no refiltra la
  serie completa. Con los mismos datos, `x` y `P` coinciden con
  `KalmanDegradacion.filtrar` (prueba de regresión).
- Hay un filtro por cada rueda además del agregado. `prediccion.por_rueda` añade
  media y bandas por rueda como **claves nuevas**; `media`, `banda_inf`,
  `banda_sup` y `laps_pred` conservan su forma y significado.
- La vuelta en curso entra como observación derivada con `R` ampliado según su
  fracción: `R` al cerrarse y hasta `factor·R` al empezar
  (`vivo.r_vuelta_parcial_factor = 4.0`). Se aplica sobre una copia del estado,
  así que consultar `estado()` dos veces no acumula esa vuelta.
- Cambiar de stint (vuelta atrás) o detectar neumáticos nuevos limpia también la
  serie, los filtros y la predicción: la degradación vieja no se arrastra.

Verificación: `22 passed` en `tests/test_motor_vivo.py` y `210 passed` en la
suite completa (204 de la Fase 3 más 6 pruebas nuevas). Resto de mejoras
pendiente: solo **C**, validación con datos reales, a cargo del usuario.

---

## Fase 5: osciloscopio de seis paneles y captura viva → Predicción

Está dividida en dos etapas: **A** para el osciloscopio y **B** para el puente
entre la captura guardada y la pestaña Predicción. No se toca ningún algoritmo
científico ni la etiqueta de entrenamiento.

### Etapa A — seis canales en el osciloscopio

Antes la vista En vivo dibujaba **un solo canal** (`next(iter(series))`) y nunca
enviaba el control de canales al WebSocket, así que el backend seguía con su
lista por defecto. Además, la llamada REST `vivo_ventana` no tenía señal
conectada: el resultado se perdía.

- La GUI envía `{"canales": [...], "n": 500}` por `/api/vivo/stream` al
  conectarse. Los seis canales son `throttle`, `brake`, `temp_core_c_fl`,
  `temp_core_c_fr`, `temp_core_c_rl` y `temp_core_c_rr` (`CANALES_VIVO`).
- Seis paneles apilados comparten el eje de tiempo. Cada panel tiene su propio
  `PlotWidget`, cursor y zoom independiente; el botón **Ver todas las ventanas**
  devuelve los seis al encuadre inicial.
- `_on_mensaje_vivo` dibuja las seis series. Si un canal no llega en la trama,
  el panel muestra `· sin datos` en lugar de quedar en blanco sin explicación.
- `ApiClient.vivo_control()` envía el JSON por el socket vivo y se eliminó la
  llamada REST muerta.

### Etapa B — la captura guardada se puede predecir

La captura en vivo **sí** se guardaba en `data/vivo/`, pero no había forma de
usarla desde la GUI y la pestaña Predicción seguía con la sesión anterior. Ahora:

- `POST /api/vivo/cargar` recibe `{"archivo": "<nombre>"}`, lo restringe a
  `data/vivo/` (sin rutas ni subcarpetas), procesa el CSV y lo deja **activo**
  en la caché de sesiones. Devuelve el mismo resumen que
  `/api/sesiones/cargar`.
- `VivoSesion.cargar_en_cache()` valida el nombre y el sufijo `.csv`; el router
  responde `404` si no existe y `422` si no se puede procesar.
- En la GUI, el panel de estado muestra la ruta guardada y su tamaño, y el
  botón **Cargar captura en Predicción** procesa la captura sin copiarla a
  `data/raw/`. Al terminar, la ventana pasa a modo archivo y las demás pestañas
  recalculan con la sesión nueva.
- El estado formatea la degradación por rueda y la predicción (media y banda) en
  lugar de imprimir diccionarios. Mientras no haya dos vueltas cerradas, dice
  `faltan N vueltas cerradas (x/2)`: no es un error, es el requisito del Kalman
  de nivel+pendiente (`MIN_VUELTAS_PREDICCION`).
- `GET /api/vivo/estado` añade `tamano_kb`, `vueltas_cerradas`,
  `vueltas_para_predecir` y `prediccion_lista` como claves nuevas.
- Se corrigió un **fantasma de vuelta** en `limpieza.resamplear`: el filtro
  antialias redondeaba el transitorio del borde a `lap = 0`. Ahora `lap` se
  conserva como etiqueta y solo se corrige si cae fuera de las vueltas reales
  del CSV. La captura `ac_20261130_175807.csv` pasa de `{0: 1, 1: 19874}` a
  `{1: 19875}`.

### Contratos y compatibilidad

| Superficie | Cambio | Compatibilidad |
|---|---|---|
| `POST /api/vivo/cargar` | Endpoint nuevo. | No afecta a los existentes. |
| `GET /api/vivo/estado` | Claves nuevas `tamano_kb`, `vueltas_cerradas`, `vueltas_para_predecir`, `prediccion_lista`. | Las claves anteriores se conservan. |
| `ApiClient.vivo_control()` / `vivo_cargar()` | Métodos nuevos. | Ninguna llamada existente cambia. |
| `limpieza.resamplear()` | `lap` ya no se interpola ni se filtra con antialias. | El resto de columnas mantiene su tratamiento. |

### Verificación

```bash
python -m pytest tests/test_limpieza.py -q
python -m pytest tests/test_vivo_api.py tests/test_motor_vivo.py -q
python -m pytest tests/test_gui.py -q
python -m pytest -q
```

Resultados: `12 passed` en limpieza, `40 passed` en vivo + motor, `46 passed` en
GUI y `221 passed, 1 skipped` en la suite completa. `compileall` y
`git diff --check` sin errores.

La captura real de una sola vuelta sigue sin producir predicción: `lap = 1` en
todo el CSV significa cero vueltas cerradas, y el Kalman necesita al menos dos.
Eso es esperado y se explica en la interfaz; la validación con datos reales
sigue siendo la sección **C**, a cargo del usuario.
