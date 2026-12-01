"""Motor de análisis en vivo y logger CSV (Etapa 3).

:class:`MotorVivo` consume el :class:`~sim.fuentes.BusTiempoReal` y calcula, sin
mirar al futuro, la **degradación agregada** desde el ``grip`` de AC (pico P95
de las primeras vueltas del stint) o desde la columna ``degradacion`` inyectada
en modo seco, además de features, predicción agregada con Kalman y el espectro
de Welch de la ventana.

:class:`LoggerVivo` escribe el CSV **crudo** (antes del acondicionador, para
reprocesarlo en batch) con el esquema del proyecto y las columnas extra
``packetId``, ``grip_*`` y ``degradacion``.

🐴: se quitó el ``_verdad.csv``: la verdad se recalcula en batch desde el CSV
crudo. El pico se calibra con P95 y se reinicia por stint (B1); el Kalman es
incremental, con ``R`` ampliado para la vuelta en curso y predicción por rueda
(B4/B5).
"""

from __future__ import annotations

import csv
import threading
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import welch

from telemetria.pipeline import features
from telemetria.pipeline.config import RUEDAS, columnas_esquema
from telemetria.pipeline.modelo import KalmanDegradacion

from telemetria.adquisicion.fuentes import BusTiempoReal, columnas_de


def _rellenar_huecos(x: np.ndarray) -> np.ndarray | None:
    """Recorta extremos NaN e interpola los huecos internos (B9)."""
    finitos = np.isfinite(x)
    if finitos.all():
        return x
    if not finitos.any():
        return None
    i0 = int(np.argmax(finitos))
    i1 = x.size - 1 - int(np.argmax(finitos[::-1]))
    tramo = x[i0 : i1 + 1]
    t = np.arange(tramo.size, dtype=float)
    f = np.isfinite(tramo)
    return np.interp(t, t[f], tramo[f])


# B1: el pico se calibra con un percentil alto, no con un máximo que un valor
# espurio puede fijar para toda la sesión. Se congela al cerrar las primeras
# vueltas del stint y se recalibra si el grip sube de forma sostenida (neumáticos
# nuevos) o si la vuelta retrocede (nueva sesión). AC no expone un indicador de
# cambio de compuesto, así que la subida de grip es la única señal observable.
PICO_PERCENTIL = 95.0
PICO_CALIBRACION_VUELTAS = 5
PICO_MIN_MUESTRAS = 50
PICO_SUBIDA_NEUMATICOS = 0.02  # 2 % sobre el pico, medido en la mediana de la vuelta
PICO_MAX_MUESTRAS = 20000

# El Kalman nivel+pendiente necesita al menos dos vueltas cerradas: con una
# sola observacion no puede estimar tendencia. No es un fallo, es un requisito.
MIN_VUELTAS_PREDICCION = 2


class MotorVivo:
    def __init__(self, cfg: dict, bus: BusTiempoReal, *, fuente: str = "ac"):
        self.cfg = cfg
        self.bus = bus
        self.fuente = fuente
        v = cfg.get("vivo", {})
        self.W = int(round(float(v.get("ventana_s", cfg["ventana_s"])) * float(cfg["fs"])))
        self.anticipacion = int(v.get("anticipacion_vueltas", 3))
        self.nperseg = int(cfg["features"]["welch_nperseg"])

        # B4/B5: el Kalman se mantiene incremental; solo se avanza un paso cuando
        # se cierra una vuelta. El estado de la vuelta en curso se deriva en cada
        # consulta sin tocar el estado confirmado.
        kc = cfg["modelo"]["kalman"]
        self._kal = KalmanDegradacion(
            float(kc["q_nivel"]), float(kc["q_pendiente"]), float(kc["r"]),
            monotono=bool(kc.get("monotono", True)),
        )
        self._z = float(cfg["evaluacion"]["z"])
        self._r_parcial_factor = max(1.0, float(v.get("r_vuelta_parcial_factor", 4.0)))
        self._filtro: dict | None = None
        self._filtro_ruedas: dict[str, dict | None] = {w: None for w in RUEDAS}
        self._n_filtrados = 0

        self._lock = threading.Lock()
        self.n = 0
        self.ultimo: dict | None = None
        self.pico = 0.0
        self._pico_fijado = False
        self._lap_calibracion: int | None = None
        self._grip_calibracion: deque[float] = deque(maxlen=PICO_MAX_MUESTRAS)
        self._grip_vuelta: deque[float] = deque(maxlen=PICO_MAX_MUESTRAS)
        self.deg_actual: dict[str, float] = {w: float("nan") for w in RUEDAS}
        self._modo = "none"
        self.lap: int | None = None
        self._vueltas_contadas: int = 0
        self._current_time_prev: float | None = None
        self._por_vuelta: dict[int, float] = {}
        self._por_vuelta_rueda: dict[str, dict[int, float]] = {w: {} for w in RUEDAS}
        self._n_por_vuelta: dict[int, int] = {}
        self._suma = 0.0
        self._cuenta = 0
        self._suma_rueda: dict[str, float] = {w: 0.0 for w in RUEDAS}
        self._cuenta_rueda: dict[str, int] = {w: 0 for w in RUEDAS}
        bus.suscribir(self._on_muestra)

    # --- consumo ---
    def _on_muestra(self, m: dict) -> None:
        with self._lock:
            self.n += 1
            self.ultimo = m
            lap = m.get("lap")
            lap = int(lap) if lap is not None else None
            current_time = m.get("currentTime")
            current_time = float(current_time) if current_time is not None else None

            cierre = False
            if lap is not None and self.lap is not None and lap != self.lap:
                if lap < self.lap:
                    # Nueva sesión: historia, filtros y calibración del pico.
                    self._reiniciar_historia(lap)
                else:
                    # Lap de AC avanzó: cerrar la vuelta en curso.
                    self._cerrar_vuelta(self._vueltas_contadas + 1)
                    self._detectar_neumaticos(self._vueltas_contadas + 1)
                cierre = True
                self._grip_vuelta.clear()
            elif (
                current_time is not None
                and self._current_time_prev is not None
                and current_time > 1.0
                and self._current_time_prev > 5.0
                and current_time < self._current_time_prev * 0.5
            ):
                # currentTime se reinició (cruce de línea de meta) aunque lap
                # no cambiara: cerrar la vuelta en curso de forma automática.
                self._cerrar_vuelta(self._vueltas_contadas + 1)
                self._detectar_neumaticos(self._vueltas_contadas + 1)
                cierre = True
                self._grip_vuelta.clear()

            self.lap = lap
            self._current_time_prev = current_time
            self._actualizar_degradacion(m)

    def _reiniciar_historia(self, lap: int | None) -> None:
        """Limpia la serie de vueltas y el Kalman al cambiar de stint."""
        self._por_vuelta = {}
        self._por_vuelta_rueda = {w: {} for w in RUEDAS}
        self._n_por_vuelta = {}
        self._suma = 0.0
        self._cuenta = 0
        self._suma_rueda = {w: 0.0 for w in RUEDAS}
        self._cuenta_rueda = {w: 0 for w in RUEDAS}
        self._filtro = None
        self._filtro_ruedas = {w: None for w in RUEDAS}
        self._n_filtrados = 0
        self._vueltas_contadas = 0
        self._current_time_prev = None
        self._reiniciar_pico(lap)

    def _reiniciar_pico(self, lap: int | None) -> None:
        """Arranca una calibración nueva (nueva sesión o neumáticos nuevos)."""
        self.pico = 0.0
        self._pico_fijado = False
        self._lap_calibracion = lap
        self._grip_calibracion.clear()
        self._grip_vuelta.clear()
        self._current_time_prev = None

    def _paso_filtro(self, estado: dict | None, obs: float, r: float | None = None) -> dict:
        """Avanza el Kalman una vuelta sin mutar el estado recibido."""
        if estado is None:
            x = np.array([float(obs), 0.0])
            P = np.diag([1.0, 1e-4])
            nivel_prev = None
        else:
            x = estado["x"].copy()
            P = estado["P"].copy()
            nivel_prev = estado["nivel_prev"]
        x, P = self._kal.paso(x, P, float(obs), r=r, nivel_prev=nivel_prev)
        return {"x": x, "P": P, "nivel_prev": float(x[0])}

    def _detectar_neumaticos(self, lap: int) -> None:
        """Reinicia el pico si la vuelta cerrada muestra un grip mucho mayor.

        AC no publica un cambio de compuesto: solo se observa una subida
        sostenida de `tyreWear` entre vueltas. Se usa la mediana de la vuelta
        para que un pico aislado no dispare un reinicio.
        """
        if (
            not self._pico_fijado
            or self.pico <= 0.0
            or len(self._grip_vuelta) < PICO_MIN_MUESTRAS
        ):
            return
        mediana = float(np.median(np.fromiter(self._grip_vuelta, dtype=float)))
        if mediana > self.pico * (1.0 + PICO_SUBIDA_NEUMATICOS):
            # Neumáticos nuevos: la degradación previa ya no es comparable.
            self._reiniciar_historia(lap)

    def _pico_robusto(self) -> float:
        if not self._grip_calibracion:
            return 0.0
        x = np.fromiter(self._grip_calibracion, dtype=float)
        return float(np.percentile(x, PICO_PERCENTIL))

    def _actualizar_degradacion(self, m: dict) -> None:
        # ``grip = 0.0`` y NaN son centinelas de "sin señal" (modo seco/tests):
        # solo habilita la rama de grip un valor finito y positivo.
        grips = {w: _num(m.get(f"grip_{w}")) for w in RUEDAS}
        validos = [g for g in grips.values() if g is not None and g > 0]
        if validos:
            self._modo = "verdad"
            self._grip_vuelta.extend(validos)
            if not self._pico_fijado:
                self._grip_calibracion.extend(validos)
                if self._lap_calibracion is None:
                    self._lap_calibracion = self.lap
                vueltas = (
                    self.lap - self._lap_calibracion
                    if self.lap is not None and self._lap_calibracion is not None
                    else 0
                )
                congelar = (
                    vueltas >= PICO_CALIBRACION_VUELTAS
                    or len(self._grip_calibracion) >= PICO_MAX_MUESTRAS
                )
                # Recalcular el percentil en cada muestra sería costoso a 100 Hz:
                # se refresca al arrancar (para no dejar NaN tras un reinicio),
                # cada 100 valores y al congelar el pico.
                if (
                    congelar
                    or self.pico <= 0.0
                    or len(self._grip_calibracion) % 100 == 0
                ):
                    self.pico = self._pico_robusto()
                if congelar:
                    self._pico_fijado = True
            for w in RUEDAS:
                g = grips[w]
                self.deg_actual[w] = (
                    float(np.clip((self.pico - g) / self.pico, 0.0, 1.0))
                    if g is not None and g > 0 and self.pico > 0.0
                    else float("nan")
                )
        else:
            if self.pico > 0.0:
                # Sin señal de grip la calibración anterior ya no es válida.
                self._reiniciar_pico(self.lap)
            d = _num(m.get("degradacion"))
            self._modo = "verdad" if d is not None else "none"
            valor = d if d is not None else float("nan")
            for w in RUEDAS:
                self.deg_actual[w] = valor

        finitas = []
        for w in RUEDAS:
            v = self.deg_actual[w]
            if v == v:
                finitas.append(float(v))
                self._suma_rueda[w] += float(v)
                self._cuenta_rueda[w] += 1
        media = float(np.mean(finitas)) if finitas else None
        if media is not None:
            self._suma += media
            self._cuenta += 1

    def _cerrar_vuelta(self, lap: int) -> None:
        lap = int(lap)
        self._vueltas_contadas = max(self._vueltas_contadas, lap)
        if self._cuenta > 0:
            self._por_vuelta[lap] = self._suma / self._cuenta
            self._n_por_vuelta[lap] = self._cuenta
            self._filtro = self._paso_filtro(self._filtro, self._por_vuelta[lap])
            self._n_filtrados += 1
            for w in RUEDAS:
                if self._cuenta_rueda[w] > 0:
                    self._por_vuelta_rueda[w][lap] = self._suma_rueda[w] / self._cuenta_rueda[w]
                    self._filtro_ruedas[w] = self._paso_filtro(
                        self._filtro_ruedas[w], self._por_vuelta_rueda[w][lap]
                    )
        self._suma = 0.0
        self._cuenta = 0
        self._suma_rueda = {w: 0.0 for w in RUEDAS}
        self._cuenta_rueda = {w: 0 for w in RUEDAS}

    def cerrar_vuelta_actual(self) -> int | None:
        """Cierra la vuelta en curso y devuelve su numero, o None si no hay vuelta."""
        with self._lock:
            if self.lap is None:
                return None
            lap_cerrada = self._vueltas_contadas + 1
            self._cerrar_vuelta(lap_cerrada)
            self._detectar_neumaticos(lap_cerrada)
            self._grip_vuelta.clear()
            self._current_time_prev = None
            return lap_cerrada

    # --- estado ---
    def estado(self) -> dict:
        with self._lock:
            ultimo = dict(self.ultimo) if self.ultimo else None
            deg = dict(self.deg_actual)
            modo = self._modo
            lap = self.lap
            n = self.n
            pico = self.pico
            pico_fijado = self._pico_fijado
            n_filtrados = self._n_filtrados

        degradacion = {w: _num(deg[w]) for w in RUEDAS}
        validos = [v for v in degradacion.values() if v is not None]
        media = float(np.mean(validos)) if validos else None
        ventana = self.bus.ultimas(self.W)
        prediccion = self._predecir()

        return {
            "activo": n > 0,
            "fuente": self.fuente,
            "t": None if ultimo is None else round(float(ultimo.get("timestamp_s", 0.0)), 3),
            "n": n,
            "lap": lap,
            "packetId": None if ultimo is None else ultimo.get("packetId"),
            "grip": {w: _num(ultimo.get(f"grip_{w}")) if ultimo else None for w in RUEDAS},
            "degradacion": degradacion,
            "degradacion_media": None if media is None else round(media, 4),
            "degradacion_modo": modo,
            "pico_grip": None if pico <= 0.0 else round(pico, 4),
            "pico_fase": (
                "fijado" if pico_fijado else ("calibrando" if pico > 0.0 else "sin_grip")
            ),
            "prediccion": prediccion,
            "vueltas_cerradas": n_filtrados,
            "vueltas_para_predecir": MIN_VUELTAS_PREDICCION,
            "prediccion_lista": bool(prediccion.get("laps_pred")),
            "features": self._features(ventana),
            "espectro": self._espectro(ventana),
            "canales": self._canales(),
        }

    def ventana(self, n: int | None = None, canales: list[str] | None = None) -> dict:
        muestras = self.bus.ultimas(n or self.W)
        cols = canales or [c for c in ("speed_kmh",) if self._hay(c)]
        cols = [c for c in cols if self._hay(c)]
        return {
            "t": [round(float(m.get("timestamp_s", 0.0)), 3) for m in muestras],
            "series": {c: [_num(m.get(c)) for m in muestras] for c in cols},
            "lap": [m.get("lap") for m in muestras],
            "n": len(muestras),
        }

    # --- cálculos ---
    def _hay(self, col: str) -> bool:
        with self._lock:
            return bool(self.ultimo and col in self.ultimo)

    def _canales(self) -> list[str]:
        with self._lock:
            muestras = self.bus.ultimas(1)
        return columnas_de(muestras)

    def _features(self, ventana: list[dict]) -> dict | None:
        if len(ventana) < self.W:
            return None
        cols = columnas_esquema()
        if not all(c in ventana[0] for c in cols):
            return None
        df = pd.DataFrame(ventana)
        if len(np.unique(df["lap"].to_numpy())) != 1:
            return None
        datos = df[cols].to_numpy(dtype=float)
        if not np.isfinite(datos).all():
            return None
        try:
            f = features.features_ventana(df[cols], self.cfg)
        except Exception:  # noqa: BLE001 - ventana degenerada
            return None
        return {k: _num(v) for k, v in f.items()}

    def _espectro(self, ventana: list[dict]) -> dict | None:
        canal = "wheel_slip_fl"
        if len(ventana) < max(16, self.nperseg):
            return None
        x = _rellenar_huecos(
            np.array([m.get(canal, np.nan) for m in ventana], dtype=float)
        )
        if x is None or x.size < 16:
            return None
        nps = int(min(self.nperseg, x.size))
        freqs, psd = welch(x, fs=float(self.cfg["fs"]), nperseg=nps, noverlap=nps // 2)
        return {
            "canal": canal,
            "freqs": [round(float(f), 4) for f in freqs],
            "psd_db": [round(float(10.0 * np.log10(max(v, 1e-20))), 3) for v in psd],
        }

    def _r_vuelta_parcial(self, cuenta: int, n_por_vuelta: dict[int, int]) -> float:
        """R de la vuelta en curso: R al cerrarse, hasta factor·R al empezar."""
        referencia = float(np.median(list(n_por_vuelta.values()))) if n_por_vuelta else 0.0
        fraccion = min(1.0, cuenta / referencia) if referencia > 0 else 0.0
        r = float(self._kal.R[0, 0])
        return r * (1.0 + (self._r_parcial_factor - 1.0) * (1.0 - fraccion))

    def _estado_con_parcial(self, estado: dict, obs: float | None, r: float) -> dict:
        if obs is None:
            return estado
        # `_paso_filtro` copia x/P: la predicción no contamina el estado confirmado.
        return self._paso_filtro(estado, obs, r=r)

    def _predecir(self) -> dict:
        with self._lock:
            serie = dict(self._por_vuelta)
            por_rueda = {w: dict(self._por_vuelta_rueda[w]) for w in RUEDAS}
            n_por_vuelta = dict(self._n_por_vuelta)
            estado = self._filtro
            estados_rueda = dict(self._filtro_ruedas)
            n_filtrados = self._n_filtrados
            cuenta = self._cuenta
            suma = self._suma
            cuenta_rueda = dict(self._cuenta_rueda)
            suma_rueda = dict(self._suma_rueda)

        laps = sorted(serie)
        obs = [serie[l] for l in laps]
        salida = {
            "laps_obs": laps,
            "obs": [round(float(v), 4) for v in obs],
            "media": [],
            "banda_inf": [],
            "banda_sup": [],
            "laps_pred": [],
            "por_rueda": {
                w: {"media": [], "banda_inf": [], "banda_sup": []} for w in RUEDAS
            },
        }
        if n_filtrados < MIN_VUELTAS_PREDICCION or estado is None:
            return salida

        r_parcial = self._r_vuelta_parcial(cuenta, n_por_vuelta)
        parcial = suma / cuenta if cuenta > 0 else None
        medias, var = self._kal.predecir(
            self._estado_con_parcial(estado, parcial, r_parcial), self.anticipacion
        )
        desv = np.sqrt(np.maximum(var, 0.0))
        salida["laps_pred"] = [laps[-1] + i + 1 for i in range(self.anticipacion)]
        salida["media"] = [round(float(v), 4) for v in medias]
        salida["banda_inf"] = [
            round(float(v - self._z * d), 4) for v, d in zip(medias, desv)
        ]
        salida["banda_sup"] = [
            round(float(v + self._z * d), 4) for v, d in zip(medias, desv)
        ]

        for w in RUEDAS:
            ew = estados_rueda[w]
            if ew is None or len(por_rueda[w]) < 2:
                continue
            pw = suma_rueda[w] / cuenta_rueda[w] if cuenta_rueda[w] > 0 else None
            mw, vw = self._kal.predecir(
                self._estado_con_parcial(ew, pw, r_parcial), self.anticipacion
            )
            dw = np.sqrt(np.maximum(vw, 0.0))
            salida["por_rueda"][w] = {
                "media": [round(float(v), 4) for v in mw],
                "banda_inf": [
                    round(float(v - self._z * d), 4) for v, d in zip(mw, dw)
                ],
                "banda_sup": [
                    round(float(v + self._z * d), 4) for v, d in zip(mw, dw)
                ],
            }
        return salida


class LoggerVivo:
    """Escribe el CSV **crudo** con el esquema del proyecto y los extras de A5.

    El logger se suscribe a la fuente **antes** del acondicionador
    (``Fuente.suscribir_crudo``): reprocesar datos ya filtrados aplicaría un
    segundo filtro y una segunda detección de outliers (D7).
    """

    COLUMNAS_EXTRA = ("packetId", "grip_fl", "grip_fr", "grip_rl", "grip_rr", "degradacion")

    def __init__(self, dir_salida: str | Path, nombre: str):
        self.dir = Path(dir_salida)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.nombre = nombre
        self.ruta = self.dir / f"{nombre}.csv"
        self.columnas = columnas_esquema() + list(self.COLUMNAS_EXTRA)
        self._lock = threading.Lock()
        # Apertura perezosa: una fuente que nunca arranca no deja CSV vacío.
        self._fh = None
        self._w = None
        self._cerrado = False
        self.n = 0

    def registrar(self, m: dict) -> None:
        with self._lock:
            if self._cerrado or not all(c in m for c in columnas_esquema()):
                return
            if self._fh is None:
                self._fh = open(self.ruta, "w", newline="", encoding="utf-8")
                self._w = csv.writer(self._fh)
                self._w.writerow(self.columnas)
            self._w.writerow([_csv(m.get(c)) for c in self.columnas])
            self.n += 1
            if self.n % 100 == 0:
                self._fh.flush()

    def cerrar(self) -> None:
        with self._lock:
            if self._cerrado:
                return
            self._cerrado = True
            if self._fh is not None:
                try:
                    self._fh.flush()
                    self._fh.close()
                except Exception:  # noqa: BLE001
                    pass
                self._fh = None


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(f) else round(f, 4)


def _csv(v):
    if v is None:
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return "" if not np.isfinite(f) else f
