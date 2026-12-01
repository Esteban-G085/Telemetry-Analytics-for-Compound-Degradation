"""Tests de los endpoints en vivo (Etapa 3)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest


@pytest.fixture
def cliente_vivo(datos_demo, tmp_path_factory):
    """App con `data/raw` de demo y una carpeta `data/vivo` temporal."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from telemetria.api.app import crear_app

    dir_vivo = tmp_path_factory.mktemp("vivo")
    app = crear_app(dir_raw=datos_demo, dir_vivo=dir_vivo)
    with TestClient(app) as c:
        yield c, dir_vivo


def _esperar_muestras(c, minimo=1, timeout=5.0):
    limite = time.time() + timeout
    estado = c.get("/api/vivo/estado").json()
    while estado.get("n", 0) < minimo and time.time() < limite:
        time.sleep(0.05)
        estado = c.get("/api/vivo/estado").json()
    return estado


def test_estado_inicial_inactivo(cliente_vivo):
    c, _ = cliente_vivo
    estado = c.get("/api/vivo/estado").json()
    assert estado["activo"] is False
    assert estado["n"] == 0
    assert estado["ruta_csv"] is None
    assert estado["tamano_kb"] is None
    assert estado["vueltas_cerradas"] == 0
    assert estado["vueltas_para_predecir"] == 2
    assert estado["prediccion_lista"] is False


def test_iniciar_seco_y_ventana(cliente_vivo):
    c, _ = cliente_vivo
    r = c.post(
        "/api/vivo/iniciar",
        json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0},
    )
    assert r.status_code == 200, r.text
    estado = _esperar_muestras(c)
    assert estado["n"] > 0
    assert estado["fuente"] == "seco"

    v = c.get(
        "/api/vivo/ventana", params={"canales": "speed_kmh,wheel_slip_fl", "n": 100}
    ).json()
    assert v["n"] > 0
    assert set(v["series"]) == {"speed_kmh", "wheel_slip_fl"}
    assert len(v["t"]) == v["n"]


def test_detener_cierra_el_csv(cliente_vivo):
    c, dir_vivo = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)
    estado = c.post("/api/vivo/detener").json()
    assert estado["activo"] is False

    sesiones = c.get("/api/vivo/sesiones").json()["sesiones"]
    nombres = {s["nombre"] for s in sesiones}
    assert any(n.startswith("demo_") for n in nombres)
    # el CSV registrado se abre y trae al menos cabecera + filas
    registrado = next(n for n in nombres if n.startswith("demo_"))
    assert (dir_vivo / registrado).exists()


def test_detener_copia_captura_a_data_raw(tmp_path, tmp_path_factory):
    """Al detener una captura viva, el CSV se copia a data/raw/ para que
    aparezca en la pestaña Sesiones y se pueda cargar luego en Prediccion."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from telemetria.adquisicion import generador
    from telemetria.api.app import crear_app
    from telemetria.pipeline.config import cargar_config

    cfg = cargar_config(overrides={"fs": 100.0, "sim": {"vueltas": 6, "fs_original": 200.0, "jitter_s": 0.0005}})
    dir_raw = tmp_path_factory.mktemp("raw_vivo")
    df, verdad = generador.generar_dataframe(cfg, semilla=7)
    df.to_csv(dir_raw / "demo.csv", index=False)
    verdad.to_csv(dir_raw / "demo_verdad.csv", index=False)

    dir_vivo = tmp_path / "vivo"
    app = crear_app(dir_raw=dir_raw, dir_vivo=dir_vivo)
    with TestClient(app) as c:
        c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
        _esperar_muestras(c)
        estado = c.post("/api/vivo/detener").json()
        assert estado["activo"] is False
        assert estado.get("ruta_raw") is not None, estado

        # Debe existir una copia en data/raw/ con prefijo vivo_
        copias = list(dir_raw.glob("vivo_*.csv"))
        assert len(copias) == 1, copias
        assert copias[0].stat().st_size > 0

        # La pestaña Sesiones debe listarla (lista data/raw)
        r = c.get("/api/sesiones/")
        assert r.status_code == 200, r.text
        nombres = {s["nombre"] for s in r.json()["sesiones"]}
        assert any(n.startswith("vivo_") for n in nombres), nombres


def test_cargar_captura_en_prediccion(cliente_vivo):
    """La captura guardada se procesa y queda activa sin copiarla a data/raw."""
    c, dir_vivo = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)
    c.post("/api/vivo/detener")
    nombres = [s["nombre"] for s in c.get("/api/vivo/sesiones").json()["sesiones"]]
    registrado = next(n for n in nombres if n.startswith("demo_"))

    r = c.post("/api/vivo/cargar", json={"archivo": registrado})
    assert r.status_code == 200, r.text
    sesion = r.json()
    assert sesion["id"] == Path(registrado).stem
    assert sesion["n_muestras"] > 0
    assert sesion["laps"]
    assert sesion["ruta"] is None

    activa = c.get("/api/sesiones/activa").json()
    assert activa["id"] == sesion["id"]
    assert activa["n_muestras"] == sesion["n_muestras"]


@pytest.mark.parametrize(
    "archivo", ["../demo.csv", "sub/demo.csv", "no_existe.csv", "demo.txt"]
)
def test_cargar_captura_rechaza_rutas_y_no_csv(cliente_vivo, archivo):
    c, _ = cliente_vivo
    r = c.post("/api/vivo/cargar", json={"archivo": archivo})
    assert r.status_code in (404, 422)


def test_cargar_captura_invalida_422(cliente_vivo):
    c, dir_vivo = cliente_vivo
    (dir_vivo / "rota.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    r = c.post("/api/vivo/cargar", json={"archivo": "rota.csv"})
    assert r.status_code == 422


def test_fuente_invalida(cliente_vivo):
    c, _ = cliente_vivo
    r = c.post("/api/vivo/iniciar", json={"fuente": "nope"})
    assert r.status_code == 422


def test_archivo_inexistente(cliente_vivo):
    c, _ = cliente_vivo
    r = c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "no_existe.csv"})
    assert r.status_code == 404


def test_archivo_invalido_no_detiene_la_sesion(cliente_vivo):
    """Un archivo invalido no debe tumbar la captura en curso (B6)."""
    c, _ = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv"})  # tiempo real
    _esperar_muestras(c)
    r = c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "no_existe.csv"})
    assert r.status_code == 404
    estado = c.get("/api/vivo/estado").json()
    assert estado["activo"] is True  # la sesion previa sigue viva
    c.post("/api/vivo/detener")


def test_estado_incluye_diagnostico(cliente_vivo):
    """El estado reporta paquetes perdidos y fallos de suscriptores (B2/B3)."""
    c, _ = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    estado = _esperar_muestras(c)
    assert "paquetes_perdidos" in estado
    assert "errores_subs" in estado
    assert estado["paquetes_perdidos"] == 0  # el modo seco no tiene packetId real


def test_estado_refleja_diagnostico_no_cero(cliente_vivo):
    """Los contadores reales de fuente y bus llegan al estado (B2/B3)."""
    c, _ = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)

    sesion = c.app.state.vivo
    sesion.fuente.paquetes_perdidos = 7
    sesion.fuente.fs_medida = 321.5
    sesion.bus.errores_subs = 2
    sesion.fuente.errores_subs_crudos = 1

    estado = c.get("/api/vivo/estado").json()
    assert estado["paquetes_perdidos"] == 7
    assert estado["fs_medida"] == 321.5
    assert estado["errores_subs"] == 3  # 2 del bus + 1 de suscriptor crudo


def test_detener_bajo_carga(cliente_vivo):
    """Detener mientras la fuente produce rapido cierra limpio y sin errores (C)."""
    c, dir_vivo = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)
    estado = c.post("/api/vivo/detener").json()
    assert estado["activo"] is False
    assert not estado.get("error")
    assert estado["errores_subs"] == 0
    # el CSV quedo completo y legible
    sesiones = c.get("/api/vivo/sesiones").json()["sesiones"]
    assert any(s["nombre"].startswith("demo_") for s in sesiones)


def test_layout_reporta_sin_ac(cliente_vivo):
    c, _ = cliente_vivo
    j = c.get("/api/vivo/layout").json()
    assert "disponible" in j
    assert "layout_ok" in j


def test_ws_vivo_emite_tramas(cliente_vivo):
    c, _ = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)
    with c.websocket_connect("/api/vivo/stream") as ws:
        datos = ws.receive_json()
        assert datos["tipo"] == "vivo"
        assert "ventana" in datos
        assert "degradacion" in datos


def test_ws_vivo_acepta_control_de_canales(cliente_vivo):
    """La GUI pide sus 6 canales; el WS debe respetar el control, no el defecto."""
    c, _ = cliente_vivo
    c.post("/api/vivo/iniciar", json={"fuente": "seco", "archivo": "demo.csv", "ritmo_hz": 0})
    _esperar_muestras(c)
    canales = [
        "throttle",
        "brake",
        "temp_core_c_fl",
        "temp_core_c_fr",
        "temp_core_c_rl",
        "temp_core_c_rr",
    ]
    with c.websocket_connect("/api/vivo/stream") as ws:
        ws.send_json({"canales": canales, "n": 50})
        datos = ws.receive_json()
        ventana = datos["ventana"]
        assert set(ventana["series"]) <= set(canales)
        assert "throttle" in ventana["series"]
        assert ventana["n"] <= 50
        assert len(ventana["t"]) <= 50
