"""Tests del motor de análisis en vivo y del logger CSV (Etapa 3)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from telemetria.adquisicion.fuentes import BusTiempoReal
from telemetria.adquisicion.motor_vivo import LoggerVivo, MotorVivo
from telemetria.pipeline.config import columnas_esquema
from telemetria.pipeline.modelo import KalmanDegradacion

RUEDAS = ("fl", "fr", "rl", "rr")


def _muestra(i, lap, grip, degradacion=None):
    m = {
        "timestamp_s": i / 100.0,
        "lap": lap,
        "speed_kmh": 120.0,
        "throttle": 0.4,
        "brake": 0.0,
        "steering": 0.05,
        "fuel_kg": 40.0 - 0.001 * i,
    }
    for w in RUEDAS:
        m[f"temp_core_c_{w}"] = 95.0
        m[f"pressure_psi_{w}"] = 26.0
        m[f"wheel_slip_{w}"] = 0.2
        m[f"wheel_load_n_{w}"] = 4200.0
        m[f"dirty_level_{w}"] = 0.0
        m[f"grip_{w}"] = grip
    if degradacion is not None:
        m["degradacion"] = degradacion
    return m


def test_degradacion_desde_grip(cfg):
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    # el pico de grip se alcanza al calentar; luego cae
    for i in range(5000):
        grip = 0.995 + 0.00002 * i if i < 100 else max(0.9, 1.01 - i * 0.00002)
        bus.publicar(_muestra(i, lap=1 + i // 1000, grip=grip))
    estado = motor.estado()
    assert estado["degradacion_modo"] == "verdad"
    assert 0.0 < estado["degradacion"]["fl"] <= 1.0
    assert 0.0 < estado["degradacion_media"] <= 1.0


def test_degradacion_desde_columna_inyectada(cfg):
    """``grip = 0.0`` es centinela de "sin senal": manda la columna inyectada."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    for i in range(200):
        bus.publicar(_muestra(i, lap=1, grip=0.0, degradacion=min(1.0, i / 200.0)))
    estado = motor.estado()
    assert estado["degradacion_modo"] == "verdad"
    assert estado["degradacion"]["rr"] == estado["degradacion"]["fl"]
    assert estado["degradacion"]["fl"] > 0.9


def test_grip_nan_cae_a_columna_inyectada(cfg):
    """Grip NaN no habilita la rama de grip: se usa la columna ``degradacion``."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    for i in range(200):
        bus.publicar(
            _muestra(i, lap=1, grip=float("nan"), degradacion=min(1.0, i / 200.0))
        )
    estado = motor.estado()
    assert estado["degradacion_modo"] == "verdad"
    assert estado["degradacion"]["fl"] > 0.9


def test_prediccion_tras_varias_vueltas(cfg):
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    i = 0
    for lap in range(1, 7):
        for _ in range(1000):
            bus.publicar(_muestra(i, lap=lap, grip=0.0, degradacion=0.05 * lap))
            i += 1
    pred = motor.estado()["prediccion"]
    assert len(pred["laps_pred"]) == cfg["vivo"]["anticipacion_vueltas"]
    assert len(pred["media"]) == len(pred["laps_pred"])
    assert pred["media"][-1] >= pred["media"][0]


def test_estado_sin_datos(cfg):
    bus = BusTiempoReal()
    motor = MotorVivo(cfg, bus)
    estado = motor.estado()
    assert estado["activo"] is False
    assert estado["n"] == 0
    assert estado["prediccion"]["media"] == []
    assert estado["pico_grip"] is None
    assert estado["pico_fase"] == "sin_grip"


def test_logger_escribe_esquema(tmp_path):
    logger = LoggerVivo(tmp_path, "captura")
    for i in range(10):
        logger.registrar(_muestra(i, lap=1, grip=0.99, degradacion=0.01 * i))
    logger.cerrar()
    crudo = pd.read_csv(logger.ruta)
    assert list(crudo.columns) == columnas_esquema() + list(LoggerVivo.COLUMNAS_EXTRA)
    assert len(crudo) == 10


def test_logger_guarda_grip_y_degradacion(tmp_path):
    logger = LoggerVivo(tmp_path, "captura")
    for i in range(5):
        logger.registrar(_muestra(i, lap=1, grip=0.95 - i * 0.001))
    logger.cerrar()
    crudo = pd.read_csv(logger.ruta)
    assert crudo["grip_fl"].notna().all()
    assert crudo["degradacion"].isna().all()  # sin etiqueta -> vacio


def test_logger_crea_archivo_al_primer_registro(tmp_path):
    """El CSV no existe hasta el primer registro: una fuente que no arranca
    no deja un archivo con solo la cabecera."""
    logger = LoggerVivo(tmp_path, "perezoso")
    assert not logger.ruta.exists()
    logger.registrar(_muestra(0, lap=1, grip=0.95))
    assert logger.ruta.exists()
    logger.cerrar()


def test_logger_ignora_escritura_tras_cerrar(tmp_path):
    """Escribir despues de cerrar no lanza: escritura tardia de un hilo."""
    logger = LoggerVivo(tmp_path, "tardia")
    logger.registrar(_muestra(0, lap=1, grip=0.95))
    logger.cerrar()
    n = logger.n
    logger.registrar(_muestra(1, lap=1, grip=0.95))  # no debe lanzar ni crecer
    assert logger.n == n


def test_reinicio_stint_al_retroceder_vuelta(cfg):
    """Si la vuelta retrocede (nueva sesion) se limpia la historia."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    for lap in (1, 2, 3, 4):
        for _ in range(300):
            bus.publicar(_muestra(0, lap=lap, grip=0.0, degradacion=0.1 * lap))
    assert motor._por_vuelta  # hay historia acumulada
    bus.publicar(_muestra(0, lap=1, grip=0.0, degradacion=0.0))
    assert motor._por_vuelta == {}
    assert motor._cuenta == 1  # la muestra nueva ya abre el acumulador


def test_espectro_interpola_huecos(cfg):
    """El Welch en vivo no debe concatenar muestras separadas por NaN."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    ventana = []
    for i in range(200):
        m = _muestra(i, lap=1, grip=0.0, degradacion=0.0)
        if 50 <= i < 60:
            m["wheel_slip_fl"] = float("nan")  # hueco interno
        ventana.append(m)
    esp = motor._espectro(ventana)
    assert esp is not None
    assert all(np.isfinite(v) for v in esp["psd_db"])


def test_features_no_vacias_con_ventana_2s(cfg):
    """Con la ventana de 2 s las features en vivo dejan de ser None."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    assert motor.W == 200
    for i in range(motor.W):
        bus.publicar(_muestra(i, lap=1, grip=0.0, degradacion=0.0))
    assert motor.estado()["features"] is not None


# --- B1: pico robusto y reiniciable ----------------------------------------
def test_pico_robusto_ignora_spike_aislado(cfg):
    """Un grip espurio no fija el pico de toda la sesión."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    for i in range(200):
        bus.publicar(_muestra(i, lap=1, grip=0.90))
    bus.publicar(_muestra(200, lap=1, grip=1.00))  # spike aislado

    estado = motor.estado()
    assert estado["pico_fase"] == "calibrando"
    assert estado["pico_grip"] is not None
    assert estado["pico_grip"] < 0.92  # el P95 ignora el 1.00
    assert estado["degradacion_media"] < 0.02


def test_pico_se_congela_tras_cinco_vueltas(cfg):
    """Tras calibrar, la degradación posterior no baja el pico."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    i = 0
    for lap in range(1, 7):
        for _ in range(100):
            bus.publicar(_muestra(i, lap=lap, grip=0.95))
            i += 1
    assert motor._pico_fijado is True
    assert motor.estado()["pico_fase"] == "fijado"
    pico = motor.pico
    for _ in range(100):
        bus.publicar(_muestra(i, lap=6, grip=0.80))
        i += 1
    assert motor.pico == pico
    assert motor.estado()["degradacion_media"] > 0.0


def test_cambio_neumaticos_reinicia_pico(cfg):
    """Una subida sostenida de grip entre vueltas recalibra el pico (B1)."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    i = 0
    for lap in range(1, 7):
        for _ in range(100):
            bus.publicar(_muestra(i, lap=lap, grip=0.90))
            i += 1
    assert motor._pico_fijado is True

    for _ in range(100):
        bus.publicar(_muestra(i, lap=7, grip=0.99))  # neumáticos nuevos
        i += 1
    assert motor._pico_fijado is True  # todavía no se ha cerrado la vuelta

    bus.publicar(_muestra(i, lap=8, grip=0.99))
    assert motor._pico_fijado is False
    assert motor._lap_calibracion == 8
    assert motor.estado()["pico_fase"] == "calibrando"


def test_retroceso_vuelta_reinicia_pico(cfg):
    """Una nueva sesión (vuelta retrocede) descarta la calibración anterior."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    i = 0
    for lap in range(1, 7):
        for _ in range(100):
            bus.publicar(_muestra(i, lap=lap, grip=0.95))
            i += 1
    assert motor._pico_fijado is True

    bus.publicar(_muestra(0, lap=1, grip=0.95))
    assert motor._pico_fijado is False
    assert motor._lap_calibracion == 1
    assert motor.estado()["pico_fase"] == "calibrando"


# --- B4/B5: Kalman incremental, R parcial y predicción por rueda -----------
def _alimentar_vueltas(bus, motor, degradacion, vueltas=5, muestras=100):
    i = 0
    for lap in range(1, vueltas + 1):
        for _ in range(muestras):
            bus.publicar(
                _muestra(i, lap=lap, grip=0.0, degradacion=degradacion(lap))
            )
            i += 1
    return i


def test_kalman_incremental_equivale_a_filtrar(cfg):
    """Avanzar por vuelta cerrada da el mismo x/P que refiltrar la serie."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    i = _alimentar_vueltas(bus, motor, lambda lap: 0.05 * lap)
    bus.publicar(_muestra(i, lap=6, grip=0.0, degradacion=0.30))  # cierra la 5

    kc = cfg["modelo"]["kalman"]
    ref = KalmanDegradacion(
        kc["q_nivel"], kc["q_pendiente"], kc["r"], monotono=kc.get("monotono", True)
    ).filtrar([0.05 * lap for lap in range(1, 6)])
    np.testing.assert_allclose(motor._filtro["x"], ref["x"])
    np.testing.assert_allclose(motor._filtro["P"], ref["P"])


def test_estado_no_refiltra_el_kalman(cfg, monkeypatch):
    """`estado()` consulta el estado incremental en vez de reconstruirlo."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    _alimentar_vueltas(bus, motor, lambda lap: 0.05 * lap)

    def fallar(*args, **kwargs):
        raise AssertionError("filtrar() no debe llamarse desde estado()")

    monkeypatch.setattr(motor._kal, "filtrar", fallar)
    assert motor.estado()["prediccion"]["media"]


def test_r_vuelta_parcial_modera_salto_y_ensancha_banda(cfg):
    """Más R para la vuelta a medias: menos peso en el salto y más incertidumbre."""
    predicciones = []
    for factor in (4.0, 1.0):
        bus = BusTiempoReal(max_muestras=100000)
        motor = MotorVivo(cfg, bus, fuente="seco")
        motor._r_parcial_factor = factor
        i = _alimentar_vueltas(bus, motor, lambda lap: 0.05 * lap)
        for _ in range(20):  # vuelta 6 al 20 %, con un salto espurio
            bus.publicar(_muestra(i, lap=6, grip=0.0, degradacion=0.90))
            i += 1
        pred = motor.estado()["prediccion"]
        # una segunda consulta no debe acumular la vuelta parcial
        assert motor.estado()["prediccion"]["media"] == pred["media"]
        predicciones.append(pred)

    amplio, estrecho = predicciones
    assert amplio["media"][-1] < estrecho["media"][-1]
    ancho_amplio = amplio["banda_sup"][-1] - amplio["banda_inf"][-1]
    ancho_estrecho = estrecho["banda_sup"][-1] - estrecho["banda_inf"][-1]
    assert ancho_amplio > ancho_estrecho


def test_prediccion_por_rueda_separa_la_rueda_degradada(cfg):
    """Un Kalman por rueda evita que la media enmascare una rueda."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    i = 0
    for lap in range(1, 6):
        for _ in range(100):
            m = _muestra(i, lap=lap, grip=0.95)
            m["grip_rr"] = 0.95 - 0.01 * lap
            bus.publicar(m)
            i += 1

    pred = motor.estado()["prediccion"]
    rr = pred["por_rueda"]["rr"]["media"][-1]
    fl = pred["por_rueda"]["fl"]["media"][-1]
    assert rr > fl
    assert pred["media"][-1] > fl


def test_reinicio_stint_limpia_kalman_y_por_rueda(cfg):
    """Al retroceder la vuelta se descartan serie, filtros y predicción."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="seco")
    _alimentar_vueltas(bus, motor, lambda lap: 0.05 * lap)
    assert motor._filtro is not None

    bus.publicar(_muestra(0, lap=1, grip=0.0, degradacion=0.0))
    pred = motor.estado()["prediccion"]
    assert motor._filtro is None
    assert motor._por_vuelta == {}
    assert all(h == {} for h in motor._por_vuelta_rueda.values())
    assert pred["media"] == []
    assert all(p["media"] == [] for p in pred["por_rueda"].values())


def test_cambio_neumaticos_reinicia_tambien_el_filtro(cfg):
    """La nueva vida de neumáticos descarta la degradación histórica."""
    bus = BusTiempoReal(max_muestras=100000)
    motor = MotorVivo(cfg, bus, fuente="ac")
    i = 0
    for lap in range(1, 7):
        for _ in range(100):
            bus.publicar(_muestra(i, lap=lap, grip=0.90))
            i += 1
    assert motor._filtro is not None

    for _ in range(100):
        bus.publicar(_muestra(i, lap=7, grip=0.99))
        i += 1
    bus.publicar(_muestra(i, lap=8, grip=0.99))

    assert motor._filtro is None
    assert motor._por_vuelta == {}
    assert motor.estado()["prediccion"]["media"] == []
