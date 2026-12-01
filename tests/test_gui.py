"""Tests de humo de la GUI PySide6 (sin servidor: cliente API falso).

.verify que las pestañas arrancan sin sesion, que se refrescan al cargar una y
que sus graficos/tablas entienden el formato real de la API. Sin estos tests la
GUI puede quedar "bonita pero vacia" sin que pytest se entere.
"""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication, QFrame, QLabel

from telemetria.gui.cliente_api import ApiClient
from telemetria.gui.reduccion import presupuesto_puntos
from telemetria.gui.ventana_principal import VentanaPrincipal
from telemetria.gui.vistas.v_vivo import CANALES_VIVO

SESION = {
    "nombre": "sim_test_99.csv",
    "laps": [1, 2, 3],
    "vueltas": [
        {"lap": 1, "n_muestras": 5000},
        {"lap": 2, "n_muestras": 4990},
        {"lap": 3, "n_muestras": 1},  # como la vuelta 9 real: no da PSD
    ],
    "n_muestras": 5000,
    "canales": ["wheel_slip_fl"],
}
CANALES = [
    "timestamp_s",
    "lap",
    "wheel_slip_fl",
    "temp_core_c_fl",
    "speed_kmh",
    "throttle",
    "brake",
]


class ApiFalso(ApiClient):
    """Cliente que registra llamadas y emite senales sin tocar la red."""

    def __init__(self) -> None:
        super().__init__(base_url="http://127.0.0.1:1")
        self.llamadas: list[str] = []
        self.kwargs: dict[str, dict] = {}

    def salud(self) -> None:
        self.llamadas.append("salud")
        self.salud_recibida.emit({"version": "test"})

    def sesion_activa(self) -> None:
        self.llamadas.append("sesion_activa")
        self.error_sesion_activa.emit("404 Not Found: no hay sesion activa")

    def sesiones(self) -> None:
        self.llamadas.append("sesiones")
        self.sesiones_recibidas.emit({"sesiones": []})

    def conectar_telemetria(self) -> None:
        self.estado_telemetria.emit("conectado")

    def desconectar_telemetria(self) -> None:
        self.estado_telemetria.emit("desconectado")

    def canales(self) -> None:
        self.llamadas.append("canales")

    def espectro(self, **kwargs) -> None:
        self.llamadas.append("espectro")
        self.kwargs["espectro"] = kwargs

    def vuelta(self, **kwargs) -> None:
        self.llamadas.append("vuelta")
        self.kwargs["vuelta"] = kwargs

    def vuelta_comparar(self, **kwargs) -> None:
        self.llamadas.append("vuelta_comparar")
        self.kwargs["vuelta_comparar"] = kwargs

    def kalman(self, **kwargs) -> None:
        self.llamadas.append("kalman")

    def ridge(self, **kwargs) -> None:
        self.llamadas.append("ridge")

    def robustez(self, **kwargs) -> None:
        self.llamadas.append("robustez")
        self.kwargs["robustez"] = kwargs

    def sensores(self, **kwargs) -> None:
        self.llamadas.append("sensores")
        self.kwargs["sensores"] = kwargs

    def features(self) -> None:
        self.llamadas.append("features")

    def config(self) -> None:
        # VistaLaboratorio lo pide al construirse; sin esta redundancia el
        # cliente real intentaría hablar con el backend durante los tests.
        self.llamadas.append("config")
        self.config_recibida.emit({})

    def vivo_sesiones(self) -> None:
        self.llamadas.append("vivo_sesiones")

    def vivo_layout(self) -> None:
        self.llamadas.append("vivo_layout")

    def vivo_control(self, canales=None, n=None) -> None:
        self.llamadas.append("vivo_control")
        self.kwargs["vivo_control"] = {"canales": canales, "n": n}

    def vivo_cargar(self, archivo: str) -> None:
        self.llamadas.append("vivo_cargar")
        self.kwargs["vivo_cargar"] = {"archivo": archivo}

    def cerrar(self) -> None:
        pass


class ApiConCacheFalso(ApiClient):
    """Cliente real con `_pedir` falso para comprobar la caché de vueltas."""

    def __init__(self) -> None:
        super().__init__(base_url="http://127.0.0.1:1")
        self.peticiones = 0

    def _pedir(self, ruta, exito, error, **kwargs) -> None:
        """Simula la respuesta: ``exito`` es el callback interno, no una señal."""
        self.peticiones += 1
        exito(
            {
                "t": [0.0, 1.0, 2.0],
                "series": {"throttle": [0.0, 1.0, 0.5], "brake": [1.0, 0.0, 0.5]},
            }
        )

    def cerrar(self) -> None:
        pass


def _esperar(qt_app, condicion, timeout_s: float = 5.0) -> None:
    limite = time.perf_counter() + timeout_s
    while time.perf_counter() < limite and not condicion():
        qt_app.processEvents()
        time.sleep(0.01)
    assert condicion(), "la señal Qt no llegó a tiempo"


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def api(qt_app) -> ApiFalso:
    return ApiFalso()


@pytest.fixture
def ventana(qt_app, api) -> VentanaPrincipal:
    ventana = VentanaPrincipal(api)
    ventana.show()
    yield ventana
    ventana.close()


def test_arranca_sin_sesion_sin_textos_de_error(ventana) -> None:
    sesiones = ventana.pestanas.widget(0)
    replay = ventana.pestanas.widget(5)

    assert "Sin sesion activa" in sesiones.lbl_activa.text()
    assert "404" not in sesiones.lbl_activa.text()
    assert "404" not in replay.lbl_kpis.text()


def test_modo_archivo_desactiva_tiempo_real(ventana, api) -> None:
    assert not ventana.pestanas.isTabEnabled(6)
    assert not ventana.btn_conectar.isEnabled()
    assert not ventana.btn_desconectar.isEnabled()
    assert "Modo archivo" in ventana.lbl_modo.text()

    api.sesion_activa_recibida.emit(SESION)
    assert not ventana.pestanas.isTabEnabled(6)
    assert "Modo archivo" in ventana.lbl_modo.text()


def test_cambiar_a_modo_vivo_desactiva_pestanas_de_archivo(ventana) -> None:
    assert ventana.btn_cambiar_modo.text() == "Cambiar a modo vivo"
    ventana.btn_cambiar_modo.click()

    assert "Modo vivo" in ventana.lbl_modo.text()
    assert ventana.btn_cambiar_modo.text() == "Cambiar a modo archivo"
    assert ventana.pestanas.isTabEnabled(6)
    for indice in (0, 1, 2, 3, 4, 5):
        assert not ventana.pestanas.isTabEnabled(indice)
    assert ventana.btn_conectar.isEnabled()

    ventana.btn_cambiar_modo.click()
    assert ventana.pestanas.isTabEnabled(5)
    assert not ventana.pestanas.isTabEnabled(6)


def test_todas_las_pestanas_tienen_ayuda_arriba(ventana) -> None:
    for indice in range(ventana.pestanas.count()):
        vista = ventana.pestanas.widget(indice)
        ayuda = getattr(vista, "_ayuda", None)
        assert ayuda is not None, f"Pestaña {indice} sin ayuda"
        assert ayuda.text().strip()

        primera = vista._layout.itemAt(0).widget()
        assert isinstance(primera, QFrame)
        assert ayuda in primera.findChildren(QLabel)


def test_cargar_sesion_refresca_todas_las_vistas(ventana, api) -> None:
    api.llamadas.clear()
    api.sesion_activa_recibida.emit(SESION)

    for esperada in ("canales", "kalman", "ridge", "robustez", "sensores", "features"):
        assert esperada in api.llamadas


def test_espectro_y_prediccion_usan_el_formato_real_de_la_api(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})

    espectro = ventana.pestanas.widget(1)
    assert espectro.combo_canal.currentData() == "wheel_slip_fl"
    api.espectro_recibido.emit(
        {
            "canal": "wheel_slip_fl",
            "lap": 1,
            "freqs": [0.0, 1.0, 2.0],
            "psd_limpio_db": [-10.0, -20.0, -30.0],
            "psd_crudo_db": [-5.0, -15.0, -25.0],
        }
    )
    assert len(espectro.curva_limpia.getData()[0]) == 3
    assert len(espectro.curva_cruda.getData()[0]) == 3

    prediccion = ventana.pestanas.widget(2)
    api.kalman_recibido.emit(
        {
            "laps_test": [2, 3],
            "pred": [0.2, 0.3],
            "verdad_laps": [2, 3],
            "verdad": [0.21, 0.31],
            "metricas": {"mae": 0.011, "rmse": 0.022},
        }
    )
    api.ridge_recibido.emit(
        {
            "laps_all": [1, 2, 3],
            "pred_all": [0.1, 0.2, 0.3],
            "metricas": {"mae": 0.003, "rmse": 0.004},
        }
    )
    assert len(prediccion.curva_kalman.getData()[0]) == 2
    assert len(prediccion.curva_ridge.getData()[0]) == 3
    assert prediccion.tabla.item(0, 1).text() == "0.011"
    assert prediccion.tabla.item(1, 1).text() == "0.003"


def test_prediccion_separa_particiones_bandas_e_importancias(ventana, api) -> None:
    prediccion = ventana.pestanas.widget(2)
    api.kalman_recibido.emit(
        {
            "laps_train": [1, 2],
            "laps_test": [3, 4],
            "pred": [0.3, 0.4],
            "banda_inf": [0.2, 0.3],
            "banda_sup": [0.4, 0.5],
            "verdad_laps": [3, 4],
            "verdad": [0.31, 0.41],
            "proxy_laps": [3, 4],
            "proxy": [0.3, 0.4],
            "referencia_usada": "verdad_simulada",
            "metricas": {"mae": 0.01, "rmse": 0.02, "r2": 0.8},
            "cobertura": 0.5,
            "error_caida": 0.0,
            "n_laps_train": 2,
            "n_laps_test": 2,
        }
    )
    api.ridge_recibido.emit(
        {
            "laps_all": [1, 2, 3, 4],
            "pred_all": [0.1, 0.2, 0.3, 0.4],
            "laps_train": [1, 2],
            "pred_train": [0.1, 0.2],
            "laps_test": [3, 4],
            "pred_test": [0.3, 0.4],
            "metricas": {"mae": 0.02, "rmse": 0.03, "r2": -0.25},
            "error_caida": 1.0,
            "n_laps_train": 2,
            "n_laps_test": 2,
            "importancias": [
                {"feature": "slip_mean_fl", "coeficiente": -0.3},
                {"feature": "temp_max_fl", "coeficiente": 0.8},
            ],
            "referencia_usada": "verdad_simulada",
            "verdad_laps": [3, 4],
            "verdad": [0.31, 0.41],
        }
    )

    assert list(prediccion.curva_ridge_train.getData()[0]) == [1, 2]
    assert list(prediccion.curva_ridge_test.getData()[0]) == [3, 4]
    assert prediccion._banda_kalman is not None
    assert list(prediccion.curva_banda_inf.getData()[0]) == [3, 4]
    assert prediccion.tabla.item(0, 3).text() == "0.8"
    assert prediccion.tabla.item(0, 4).text() == "0.5"
    assert prediccion.tabla.item(0, 5).text() == "0"
    assert prediccion.tabla.item(1, 3).text() == "-0.25"
    assert "2 entrenamiento / 2 prueba" in prediccion.lbl_evaluacion.text()
    assert "simulada" in prediccion.lbl_referencia.text()

    nombres = [
        prediccion.tabla_importancias.item(i, 0).text()
        for i in range(prediccion.tabla_importancias.rowCount())
    ]
    assert nombres == ["temp_max_fl", "slip_mean_fl"]
    assert "Temperatura" in prediccion.tabla_importancias.item(0, 0).toolTip()
    assert prediccion._barras_importancias is not None

    prediccion.combo_orden_importancias.setCurrentIndex(2)
    nombres = [
        prediccion.tabla_importancias.item(i, 0).text()
        for i in range(prediccion.tabla_importancias.rowCount())
    ]
    assert nombres == ["slip_mean_fl", "temp_max_fl"]


def test_selectores_ocultan_contexto_y_usan_nombres_amables(ventana, api) -> None:
    api.canales_recibidos.emit({"canales": CANALES})
    espectro = ventana.pestanas.widget(1)
    replay = ventana.pestanas.widget(5)

    for combo in (espectro.combo_canal, replay.combo_canal):
        claves = [combo.itemData(i) for i in range(combo.count())]
        assert "timestamp_s" not in claves
        assert "lap" not in claves
        assert "wheel_slip_fl" in claves

        fila = combo.findData("wheel_slip_fl")
        assert combo.itemText(fila) == "Deslizamiento FL (delantera izquierda)"
        assert combo.itemData(fila, Qt.ItemDataRole.ToolTipRole)

    claves_lista = [
        replay.lista_comparar.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(replay.lista_comparar.count())
    ]
    assert "timestamp_s" not in claves_lista
    assert "lap" not in claves_lista


def test_espectro_solo_pide_vueltas_de_la_sesion(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    espectro = ventana.pestanas.widget(1)

    assert espectro.spin_lap.minimum() == 0  # 0 = "Todas"
    assert espectro.spin_lap.maximum() == 2
    assert espectro._laps == [1, 2]  # la vuelta 3 tiene 1 muestra

    api.llamadas.clear()
    espectro.spin_lap.setValue(2)
    assert "espectro" in api.llamadas
    assert api.kwargs["espectro"]["lap"] == 2

    # Un valor externo fuera de rango no debe llegar al backend (evita 422).
    espectro.spin_lap.blockSignals(True)
    espectro.spin_lap.setRange(0, 1000)
    espectro.spin_lap.setValue(999)
    espectro.spin_lap.blockSignals(False)
    api.llamadas.clear()
    espectro._solicitar_espectro()
    assert "espectro" not in api.llamadas


def test_espectro_traduce_el_422(ventana, api) -> None:
    espectro = ventana.pestanas.widget(1)
    api.error_espectro.emit(
        "Client error '422 Unprocessable Entity' for url 'http://.../espectro'"
    )
    titulo = espectro.grafico.getPlotItem().titleLabel.text
    assert "422" not in titulo
    assert "muestras suficientes" in titulo


def test_paleta_clara_unica(qt_app) -> None:
    import pyqtgraph as pg

    from telemetria.gui.paleta import PAPEL, TEXTO, aplicar_paleta_clara

    aplicar_paleta_clara(qt_app)
    assert pg.getConfigOption("background") == PAPEL
    assert pg.getConfigOption("foreground") == TEXTO


def test_replay_no_manda_texto_de_error_como_canal(ventana, api) -> None:
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    assert replay.combo_canal.currentData() == "wheel_slip_fl"
    api.vuelta_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 0.01],
            "series": {"wheel_slip_fl": [0.1, 0.2]},
            "crudo": {"wheel_slip_fl": [0.11, 0.21]},
            "outliers": {},
            "kpis": {"n_invalidos": 0, "outliers_total": 0},
            "n_total": 2,
        }
    )
    assert len(replay.curva_limpia.getData()[0]) == 2


def test_replay_preset_y_comparador_multisenal(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    # El preset "Acelerador + freno" se activa por defecto: su chip debe estar marcado.
    chip = next(
        b for b in replay.btn_preset_group.buttons() if b.text() == "Acelerador + freno"
    )
    assert chip.isChecked()
    marcados = [
        replay.lista_comparar.item(i).data(Qt.ItemDataRole.UserRole)
        for i in range(replay.lista_comparar.count())
        if replay.lista_comparar.item(i).checkState() == Qt.CheckState.Checked
    ]
    assert marcados == ["throttle", "brake"]
    assert api.kwargs["vuelta_comparar"]["lap"] == 1
    assert api.kwargs["vuelta_comparar"]["canales"] == ["throttle", "brake"]

    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 0.5, 1.0],
            "series": {
                "throttle": [0.0, 1.0, 0.5],
                "brake": [1.0, 0.0, 0.5],
            },
        }
    )
    assert set(replay._curvas_comparar) == {"throttle", "brake"}
    assert replay._curvas_comparar["throttle"].name() == "Acelerador"
    assert replay._curvas_comparar["brake"].name() == "Freno"
    # Las senales de control se dibujan como escalon: 3 puntos -> 5 (2n-1).
    assert len(replay._curvas_comparar["throttle"].getData()[0]) == 5
    titulo = replay.grafico_comparar.getPlotItem().titleLabel.text
    assert "señales" in titulo


def test_replay_normaliza_distintas_unidades(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    replay.chk_normalizar.setChecked(True)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [10.0, 20.0, 30.0],
                "brake": [100.0, 200.0, 300.0],
            },
        }
    )
    for curva in replay._curvas_comparar.values():
        y = curva.getData()[1]
        assert min(y) == pytest.approx(0.0)
        assert max(y) == pytest.approx(1.0)
    assert replay._curvas_comparar["throttle"].name() == "Acelerador (10.00–30.00)"


def test_replay_comparacion_respeta_el_orden_elegido(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    # PySide entrega el dict ordenado por clave ('brake' antes que 'throttle').
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "brake": [1.0, 0.0, 0.5],
                "throttle": [0.0, 1.0, 0.5],
            },
        }
    )
    assert list(replay._curvas_comparar) == ["throttle", "brake"]
    color_throttle = replay._curvas_comparar["throttle"].opts["pen"].color().name()
    color_brake = replay._curvas_comparar["brake"].opts["pen"].color().name()
    assert color_throttle != color_brake


def test_replay_progreso_y_diferencia(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [0.0, 1.0, 0.5],
                "brake": [1.0, 0.0, 0.5],
            },
        }
    )

    replay.chk_progreso.setChecked(True)
    # Progreso con efecto de escalon: 3 puntos -> 5 (2n-1).
    assert replay._curvas_comparar["throttle"].getData()[0] == pytest.approx(
        [0.0, 50.0, 50.0, 100.0, 100.0]
    )
    etiqueta_x = replay.grafico_comparar.getPlotItem().getAxis("bottom").labelText
    assert "Progreso" in etiqueta_x

    replay.chk_diferencia.setChecked(True)
    assert replay._curva_diferencia is not None
    # Diferencia sobre rejilla temporal comun [0, 50, 100]:
    # throttle=[0,1,0.5], brake=[1,0,0.5] -> diff=[-1,1,0]
    assert replay._curva_diferencia.getData()[1] == pytest.approx(
        [-1.0, 1.0, 0.0]
        )


def test_replay_velocidad_deslizamiento_continuas(ventana, api) -> None:
    """Dos senales continuas (no de control) se dibujan sin efecto de escalon."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    # Seleccionar manualmente velocidad y deslizamiento
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("speed_kmh", "wheel_slip_fl") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "speed_kmh": [0.0, 50.0, 100.0],
                "wheel_slip_fl": [0.1, 0.2, 0.15],
            },
        }
    )
    assert set(replay._curvas_comparar) == {"speed_kmh", "wheel_slip_fl"}
    # Senales continuas: 3 puntos, sin duplicacion de escalon.
    assert len(replay._curvas_comparar["speed_kmh"].getData()[0]) == 3


def test_replay_acelerador_velocidad_mixtas(ventana, api) -> None:
    """Senal de control (throttle) + continua (speed_kmh): coordenadas propias."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("throttle", "speed_kmh") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [0.0, 1.0, 0.0],
                "speed_kmh": [0.0, 50.0, 100.0],
            },
        }
    )
    assert set(replay._curvas_comparar) == {"throttle", "speed_kmh"}
    # Throttle es de control: 3 puntos -> 5 con escalon.
    assert len(replay._curvas_comparar["throttle"].getData()[0]) == 5
    # Velocidad es continua: 3 puntos sin duplicar.
    assert len(replay._curvas_comparar["speed_kmh"].getData()[0]) == 3


def test_replay_freno_temperatura_mixtas(ventana, api) -> None:
    """Senal de control (brake) + temperatura continua."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("brake", "temp_core_c_fl") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "brake": [0.0, 1.0, 0.0],
                "temp_core_c_fl": [80.0, 81.0, 80.5],
            },
        }
    )
    assert set(replay._curvas_comparar) == {"brake", "temp_core_c_fl"}
    assert len(replay._curvas_comparar["brake"].getData()[0]) == 5
    assert len(replay._curvas_comparar["temp_core_c_fl"].getData()[0]) == 3


def test_replay_diferencia_senales_mixtas(ventana, api) -> None:
    """Diferencia A-B con senal de control + continua: interpola en rejilla comun."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("throttle", "speed_kmh") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [0.0, 1.0, 0.0],
                "speed_kmh": [0.0, 50.0, 100.0],
            },
        }
    )
    replay.chk_diferencia.setChecked(True)
    assert replay._curva_diferencia is not None
    # 3 puntos en rejilla comun: [0, 50, 100]
    assert len(replay._curva_diferencia.getData()[1]) == 3


def test_replay_contador_puntos_con_escalon(ventana, api) -> None:
    """El contador separa originales, LTTB y duplicados de escalon."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("throttle", "brake") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [0.0, 1.0, 0.5],
                "brake": [1.0, 0.0, 0.5],
            },
        }
    )
    texto = replay.lbl_puntos.text()
    assert "Original:" in texto
    assert "LTTB:" in texto
    assert "escalon extra:" in texto


def test_replay_normalizacion_y_cursor(ventana, api) -> None:
    """Con normalizacion activada, el cursor muestra 0-1 y rangos originales."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("throttle", "brake") else Qt.CheckState.Unchecked
        )
    replay.chk_normalizar.setChecked(True)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [10.0, 20.0, 30.0],
                "brake": [100.0, 200.0, 300.0],
            },
        }
    )
    for curva in replay._curvas_comparar.values():
        y = curva.getData()[1]
        assert min(y) == pytest.approx(0.0)
        assert max(y) == pytest.approx(1.0)
    assert "0–1" in replay.grafico_comparar.getPlotItem().getAxis("left").labelText


def test_replay_zoom_redibuja_curvas_escalon(ventana, api) -> None:
    """Al hacer zoom, las curvas de escalon se redibujan con coordenadas propias."""
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    for i in range(replay.lista_comparar.count()):
        item = replay.lista_comparar.item(i)
        canal = item.data(Qt.ItemDataRole.UserRole)
        item.setCheckState(
            Qt.CheckState.Checked if canal in ("throttle", "brake") else Qt.CheckState.Unchecked
        )
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0, 3.0, 4.0],
            "series": {
                "throttle": [0.0, 1.0, 1.0, 0.0, 0.0],
                "brake": [0.0, 0.0, 1.0, 1.0, 0.0],
            },
        }
    )
    # Simular zoom: cambiar el rango visible y disparar redibujado.
    vb = replay.grafico_comparar.plotItem.vb
    vb.setXRange(1.0, 3.0, padding=0)
    replay._al_cambiar_rango_comparacion()
    # Las curvas deben seguir teniendo coordenadas compatibles X/Y.
    for canal, curva in replay._curvas_comparar.items():
        x, y = curva.getData()
        assert len(x) == len(y)


def test_replay_cursor_y_encuadre(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [10.0, 20.0, 30.0],
                "brake": [100.0, 200.0, 300.0],
            },
        }
    )

    pos = replay.grafico_comparar.plotItem.sceneBoundingRect().center()
    replay._cursor_comparar.mover(pos)
    texto = replay._cursor_comparar.lectura
    assert "Acelerador" in texto
    assert "Freno" in texto

    replay.grafico_comparar.setXRange(0.4, 0.6)
    replay.btn_encuadrar.click()
    x_min, x_max = replay.grafico_comparar.plotItem.vb.viewRange()[0]
    assert (x_min, x_max) == pytest.approx((0.0, 2.0), abs=0.1)


def test_vivo_llena_archivos_y_layout(ventana, api) -> None:
    vivo = ventana.pestanas.widget(6)
    api.vivo_sesiones_recibidas.emit(
        [
            {"nombre": "captura.csv", "kb": 12.5},
            {"nombre": "sim_test_99.csv", "kb": 36600.0, "origen": "raw"},
        ]
    )
    assert vivo.combo_archivo.count() == 2
    assert vivo.combo_archivo.currentText() == "sim_test_99.csv"

    api.vivo_layout_recibido.emit(
        {"disponible": False, "layout_ok": False, "error": None}
    )
    assert "AC publicando: no" in vivo.lbl_layout.text()


def test_robustez_separa_ablacion_individual_y_combinada(ventana, api) -> None:
    robustez = ventana.pestanas.widget(4)
    robustez.combo_sensor.setCurrentText("wheel_slip")
    robustez.combo_rueda.setCurrentText("fl")
    robustez.btn_anadir.click()
    assert robustez.tabla_seleccion.rowCount() == 1

    robustez.btn_sensores.click()
    assert api.kwargs["sensores"]["modo"] == "individual"
    api.sensores_recibidos.emit(
        {
            "modo": "individual",
            "mae_base": 0.09,
            "resultados": [
                {
                    "caidos": [{"canal": "wheel_slip", "rueda": "fl"}],
                    "columnas_quitadas": ["slip_mean_fl"],
                    "mae": 0.12,
                    "delta": 0.03,
                    "error": None,
                },
                {
                    "caidos": [{"canal": "temp_core_c", "rueda": "fl"}],
                    "columnas_quitadas": ["temp_max_fl"],
                    "mae": 0.10,
                    "delta": 0.01,
                    "error": None,
                },
            ],
        }
    )
    assert robustez.tabla_sensores.rowCount() == 2
    assert robustez.tabla_sensores.item(0, 0).text() == "wheel_slip"
    assert robustez.tabla_sensores.item(0, 2).text() == "0.12"
    assert robustez.tabla_sensores.item(0, 3).text() == "0.03"
    assert "slip_mean_fl" in robustez.tabla_sensores.item(0, 4).text()
    assert "Error sin fallos: 0.09" in robustez.lbl_sensores.text()
    assert "Subida: ↑ 0.03" in robustez.lbl_resultado_sensores.text()
    assert robustez._barras_ablacion is not None

    robustez.combo_modo_sensores.setCurrentIndex(1)
    robustez.btn_sensores.click()
    assert api.kwargs["sensores"]["modo"] == "combinado"
    api.sensores_recibidos.emit(
        {
            "modo": "combinado",
            "mae_base": 0.09,
            "resultados": [
                {
                    "caidos": [{"canal": "wheel_slip", "rueda": "fl"}],
                    "columnas_quitadas": ["slip_mean_fl"],
                    "mae": 0.15,
                    "delta": 0.06,
                    "error": None,
                }
            ],
        }
    )
    assert robustez.tabla_combinada.rowCount() == 1
    assert robustez.tabla_combinada.item(0, 1).text() == "0.15"
    assert robustez.tabla_sensores.rowCount() == 2
    assert robustez.tabla_sensores.item(0, 2).text() == "0.12"
    assert "conjunto" in robustez.lbl_resultado_combinado.text()
    assert robustez._barras_ablacion is not None


def test_guia_rapida_se_abre_y_explica_metricas(ventana) -> None:
    ventana.btn_guia.click()
    dialogo = ventana._dialogo_guia

    assert dialogo is not None
    assert dialogo.isVisible()
    texto = dialogo.contenido.toPlainText()
    for esperado in (
        "MAE",
        "RMSE",
        "Replay",
        "Glosario",
        "Sesiones",
        "minimapa",
        "Rango visible",
        "Unidades",
    ):
        assert esperado in texto
    dialogo.close()


def test_replay_muestra_tarjetas_de_calidad(ventana, api) -> None:
    replay = ventana.pestanas.widget(5)
    api.vuelta_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 0.01, 0.02, 0.03],
            "series": {"wheel_slip_fl": [0.1, 0.2, 0.3, 0.4]},
            "crudo": {"wheel_slip_fl": [0.1, 0.2, 9.9, 0.4]},
            "valido": [True, True, False, True],
            "outliers": {"wheel_slip_fl": [2]},
            "kpis": {"n_invalidos": 1, "outliers_total": 1},
            "n_total": 4,
        }
    )

    assert replay.lbl_muestras_validas.text() == "3"
    assert replay.lbl_descartadas.text() == "1"
    assert replay.lbl_calidad.text() == "75.0 %"
    for etiqueta in (
        replay.lbl_muestras_validas,
        replay.lbl_descartadas,
        replay.lbl_calidad,
    ):
        assert etiqueta.toolTip()


def test_prediccion_y_robustez_usan_nombres_claros(ventana, api) -> None:
    prediccion = ventana.pestanas.widget(2)
    assert prediccion.tabla.horizontalHeaderItem(1).text() == "Error medio (MAE)"
    assert prediccion.tabla.horizontalHeaderItem(2).text() == "Error grande (RMSE)"
    assert prediccion.tabla.horizontalHeaderItem(1).toolTip()
    assert not hasattr(prediccion, "spin_alpha")

    laboratorio = ventana.pestanas.widget(3)
    etiquetas_lab = [lbl.text() for lbl in laboratorio.findChildren(QLabel)]
    for esperada in (
        "Kalman · nivel (Q):",
        "Kalman · pendiente (Q):",
        "Kalman · ruido (R):",
        "Ridge · alpha:",
    ):
        assert esperada in etiquetas_lab
    assert laboratorio.spin_q_nivel.toolTip()
    assert laboratorio.spin_alpha.toolTip()

    robustez = ventana.pestanas.widget(4)
    assert robustez.tabla_sensores.horizontalHeaderItem(3).text() == "Subida del error ↑"
    assert robustez.tabla_sensores.horizontalHeaderItem(3).toolTip()
    assert robustez.spin_snr.toolTip()


def test_espectro_etiqueta_las_bandas(ventana, api) -> None:
    api.espectro_recibido.emit(
        {
            "canal": "wheel_slip_fl",
            "lap": 1,
            "freqs": [0.0, 1.0, 2.0],
            "psd_limpio_db": [-10.0, -20.0, -30.0],
            "bandas": {"baja": [0.0, 1.0], "media": [1.0, 2.0], "alta": [2.0, 3.0]},
        }
    )
    espectro = ventana.pestanas.widget(1)
    assert [e.toPlainText() for e in espectro._etiquetas_banda] == [
        "Baja",
        "Media",
        "Alta",
    ]


def test_espectro_muestra_resolucion_efectiva_y_lee_cada_curva(ventana, api) -> None:
    api.espectro_recibido.emit(
        {
            "canal": "wheel_slip_fl",
            "lap": 1,
            "fs": 100.0,
            "nperseg": 40,
            "nperseg_solicitado": 128,
            "delta_f": 2.5,
            "freqs": [0.0, 1.0, 2.0],
            "psd_limpio_db": [-10.0, -20.0, -30.0],
            "nperseg_crudo": 128,
            "delta_f_crudo": 0.7812,
            "freqs_crudo": [0.1, 0.6, 1.1, 1.6, 2.1],
            "psd_crudo_db": [-5.0, -15.0, -25.0, -35.0, -45.0],
            "bandas": {"baja": [0.0, 1.0]},
        }
    )
    espectro = ventana.pestanas.widget(1)
    texto = espectro.lbl_info_psd.text()
    assert "ventana efectiva = 40" in texto
    assert "solicitada: 128" in texto
    assert "original: 128 muestras" in texto
    assert "Δf = 2.5 Hz" in texto
    assert len(espectro.curva_cruda.getData()[0]) == 5

    espectro._cursor.mover(espectro.grafico.plotItem.sceneBoundingRect().center())
    lectura = espectro._cursor.lectura
    assert "Filtrada" in lectura and "Original" in lectura
    assert "@" in lectura


def test_replay_pide_puntos_segun_el_ancho_del_grafico(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    assert api.kwargs["vuelta"]["max_puntos"] == presupuesto_puntos(
        replay.grafico.width()
    )
    assert api.kwargs["vuelta_comparar"]["max_puntos"] == presupuesto_puntos(
        replay.grafico_comparar.width()
    )


def test_replay_zoom_redibuja_sin_repetir_peticion(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    peticiones = api.llamadas.count("vuelta_comparar")

    n = 3000
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [float(i) * 0.01 for i in range(n)],
            "series": {
                "throttle": [float(i % 100) for i in range(n)],
                "brake": [float(100 - i % 100) for i in range(n)],
            },
        }
    )
    puntos_completos = len(replay._curvas_comparar["throttle"].getData()[0])
    assert puntos_completos < n

    replay.grafico_comparar.setXRange(0.0, 5.0)
    puntos_zoom = len(replay._curvas_comparar["throttle"].getData()[0])
    assert puntos_zoom < puntos_completos
    assert api.llamadas.count("vuelta_comparar") == peticiones
    assert "LTTB" in replay.lbl_puntos.text()


def test_replay_muestra_rango_visible_y_minimapa(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    n = 3000
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [float(i) for i in range(n)],
            "series": {
                "throttle": [float(i % 100) for i in range(n)],
                "brake": [float(100 - i % 100) for i in range(n)],
            },
        }
    )

    contexto = replay.contexto_comparar
    assert contexto.minimapa.scene() is not None
    assert "Viendo:" in contexto.lbl_rango.text()
    assert "minimapa" in contexto.minimapa.toolTip().lower() or contexto.minimapa.toolTip()
    assert "Viendo:" in contexto.lbl_rango.text()
    assert "0.0–2999.0 s" in contexto.lbl_rango.text()
    assert "100 %" in contexto.lbl_rango.text()
    assert "s" in contexto.lbl_rango.toolTip() or contexto.lbl_rango.toolTip()

    replay.grafico_comparar.setXRange(1000.0, 1500.0, padding=0)
    assert "1000.0–1500.0 s" in contexto.lbl_rango.text()
    assert "17 %" in contexto.lbl_rango.text()
    inicio, fin = contexto._region.getRegion()
    assert 990 <= inicio <= 1010
    assert 1490 <= fin <= 1510

    contexto._region.setRegion((2000.0, 2500.0))
    vista = replay.grafico_comparar.plotItem.vb.viewRange()[0]
    assert 1990 <= vista[0] <= 2010
    assert 2490 <= vista[1] <= 2510

    contexto.btn_ver_todo.click()
    vista = replay.grafico_comparar.plotItem.vb.viewRange()[0]
    # Antes el padding del grafico dejaba ver hasta ~3060; ahora la vista se
    # queda en el ultimo dato, que es justo lo que evita perder la referencia.
    assert pytest.approx(vista[1], abs=1) == 2999.0
    assert "Tiempo de vuelta (s)" in replay.grafico_comparar.getAxis("bottom").labelText


def test_replay_zoom_no_se_sale_de_la_vuelta(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {"throttle": [10.0, 20.0, 30.0]},
        }
    )

    contexto = replay.contexto_comparar
    replay.grafico_comparar.setXRange(-30.0, 30.0, padding=0)
    inicio, fin = replay.grafico_comparar.plotItem.vb.viewRange()[0]
    assert inicio >= 0.0 and fin <= 2.0
    assert "0.0–2.0 s" in contexto.lbl_rango.text()

    replay.grafico_comparar.setXRange(0.5, 0.6, padding=0)
    inicio, fin = replay.grafico_comparar.plotItem.vb.viewRange()[0]
    assert inicio >= 0.0 and fin <= 2.0
    assert fin > inicio


def test_replay_zoom_en_y_no_se_sale_de_las_series(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    # Dos escalas muy distintas: el limite debe cubrirlas a las dos.
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [10.0, 20.0, 30.0],
                "brake": [1000.0, 2000.0, 3000.0],
            },
        }
    )

    contexto = replay.contexto_comparar
    replay.grafico_comparar.setYRange(-500.0, 5000.0, padding=0)
    abajo, arriba = replay.grafico_comparar.plotItem.vb.viewRange()[1]
    assert abajo >= 10.0 and arriba <= 3000.0

    contexto.btn_ver_todo.click()
    abajo, arriba = replay.grafico_comparar.plotItem.vb.viewRange()[1]
    assert abajo >= 10.0 and arriba <= 3000.0


def test_espectro_solo_ofrece_canales_de_deslizamiento(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    espectro = ventana.pestanas.widget(1)

    claves = [espectro.combo_canal.itemData(i) for i in range(espectro.combo_canal.count())]
    assert claves == ["wheel_slip_fl"]
    assert espectro.combo_canal.currentData() == "wheel_slip_fl"

    api.canales_recibidos.emit({"canales": ["temp_core_c_fl", "speed_kmh"]})
    assert espectro.combo_canal.count() == 0
    assert "Sin canales de deslizamiento" in espectro.grafico.getPlotItem().titleLabel.text


def test_robustez_pide_snr_negativo_al_cargar(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    snr = api.kwargs["robustez"]["snr_db"]
    assert min(snr) < 0.0
    assert 0.0 in snr and 40.0 in snr


def test_cursor_detalle_y_unidades(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {"speed_kmh": [10.0, 20.0, 30.0]},
            "crudo": {"speed_kmh": [11.0, 21.0, 31.0]},
        }
    )

    pos = replay.grafico.plotItem.sceneBoundingRect().center()
    replay._cursor_detalle.mover(pos)
    texto = replay._cursor_detalle.lectura
    assert "t =" in texto and "s" in texto
    assert "Filtrada" in texto and "Original" in texto
    assert "km/h" in texto


def test_replay_etiqueta_ejes_con_unidades(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)

    api.vuelta_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {"speed_kmh": [10.0, 20.0, 30.0]},
        }
    )
    assert "km/h" in replay.grafico.getAxis("left").labelText
    assert "s" in replay.contexto_detalle.lbl_rango.text()
    replay.contexto_detalle.btn_ver_todo.click()
    assert "0.0–2.0 s" in replay.contexto_detalle.lbl_rango.text()

    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {"throttle": [10.0, 20.0, 30.0]},
        }
    )
    assert "mando" in replay.grafico_comparar.getAxis("left").labelText

    replay.chk_normalizar.setChecked(True)
    assert "normalizado" in replay.grafico_comparar.getAxis("left").labelText
    assert "10.00" in replay._nombre_serie("throttle", True)

    replay.chk_progreso.setChecked(True)
    assert "Progreso de vuelta (%)" in replay.grafico_comparar.getAxis("bottom").labelText
    assert "%" in replay.contexto_comparar.lbl_rango.text()


def test_cliente_cachea_vuelta_y_limpia_al_cambiar_de_sesion(qt_app) -> None:
    api = ApiConCacheFalso()
    api._registrar_sesion({"id": "sim_test_99"})
    recibidos: list[dict] = []
    api.vuelta_comparar_recibida.connect(recibidos.append)

    params = dict(lap=1, canales=["throttle", "brake"], crudo=False, max_puntos=900)
    api.vuelta_comparar(**params)
    _esperar(qt_app, lambda: len(recibidos) >= 1)
    api.vuelta_comparar(**params)
    _esperar(qt_app, lambda: len(recibidos) >= 2)

    assert api.peticiones == 1
    assert recibidos[0] == recibidos[1]

    api._registrar_sesion({"id": "otra_sesion"})
    api.vuelta_comparar(**params)
    _esperar(qt_app, lambda: len(recibidos) >= 3)

    assert api.peticiones == 2
    api.cerrar()


def test_cursor_espectro_y_prediccion(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})

    espectro = ventana.pestanas.widget(1)
    api.espectro_recibido.emit(
        {
            "canal": "wheel_slip_fl",
            "lap": 1,
            "freqs": [0.0, 1.0, 2.0],
            "psd_limpio_db": [-10.0, -20.0, -30.0],
            "psd_crudo_db": [-5.0, -15.0, -25.0],
        }
    )
    espectro._cursor.mover(espectro.grafico.plotItem.sceneBoundingRect().center())
    texto_espectro = espectro._cursor.lectura
    assert "Hz" in texto_espectro
    assert "dB/Hz" in texto_espectro
    assert "Filtrada" in texto_espectro and "Original" in texto_espectro

    prediccion = ventana.pestanas.widget(2)
    api.kalman_recibido.emit(
        {
            "laps_test": [2, 3],
            "pred": [0.2, 0.3],
            "verdad_laps": [2, 3],
            "verdad": [0.21, 0.31],
        }
    )
    api.ridge_recibido.emit({"laps_all": [1, 2, 3], "pred_all": [0.1, 0.2, 0.3]})
    prediccion._cursor.mover(prediccion.grafico.plotItem.sceneBoundingRect().center())
    texto_prediccion = prediccion._cursor.lectura
    assert "Vuelta" in texto_prediccion
    assert "Ridge" in texto_prediccion and "Kalman" in texto_prediccion


def test_cursor_se_oculta_fuera_del_grafico(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {"throttle": [10.0, 20.0, 30.0]},
        }
    )

    replay._cursor_comparar.mover(
        replay.grafico_comparar.plotItem.sceneBoundingRect().center()
    )
    assert replay._cursor_comparar._texto.isVisible()

    replay._cursor_comparar.mover(QPointF(-10000.0, -10000.0))
    assert not replay._cursor_comparar._texto.isVisible()


def test_taller_centraliza_parametros_y_prediccion_solo_resultados(
    ventana, api
) -> None:
    assert ventana.pestanas.tabText(3) == "Taller de modelos"
    taller = ventana.pestanas.widget(3)
    prediccion = ventana.pestanas.widget(2)

    assert taller.spin_alpha.toolTip()
    taller.spin_alpha.setValue(0.5)
    taller.btn_aplicar.click()
    assert prediccion.parametros["alpha"] == 0.5
    assert "alpha 0.5" in prediccion.lbl_parametros.text()

    api.features_recibidas.emit(
        ["slip_mean_fl", "temp_max_fr", "psd_alta_rr", "otra_feature"]
    )
    nombres = [
        taller.lista_features.item(i).text()
        for i in range(taller.lista_features.count())
    ]
    assert nombres == ["slip_mean_fl", "temp_max_fr", "psd_alta_rr", "otra_feature"]
    assert "delantera izquierda" in taller.lista_features.item(0).toolTip()
    assert "banda alta" in taller.lista_features.item(2).toolTip()

    api.config_recibida.emit(
        {
            "config": {
                "modelo": {
                    "kalman": {
                        "q_nivel": 0.0002,
                        "q_pendiente": 0.00001,
                        "r": 0.001,
                        "monotono": True,
                    },
                    "ridge_alphas": [0.5],
                }
            }
        }
    )
    cabeceras = [
        taller.tabla_config.horizontalHeaderItem(i).text()
        for i in range(taller.tabla_config.columnCount())
    ]
    assert cabeceras == ["Parámetro", "Guardado", "En pantalla", "Resultado"]
    filas = [
        [
            taller.tabla_config.item(fila, columna).text()
            for columna in range(taller.tabla_config.columnCount())
        ]
        for fila in range(taller.tabla_config.rowCount())
    ]
    assert any(fila[0] == "Ridge · alpha" and fila[1] == "0.5" for fila in filas)
    assert any(fila[0] == "Kalman · nivel (Q)" and fila[1] == "0.0002" for fila in filas)


def test_taller_explica_alpha_y_corrige_tooltips(ventana, api) -> None:
    from telemetria.gui.parametros import estado_alpha, parametros_desde_config

    taller = ventana.pestanas.widget(3)
    prediccion = ventana.pestanas.widget(2)
    assert "nivel" in taller.chk_monotono.toolTip()
    assert "pendiente" in taller.chk_monotono.toolTip()
    assert "config.yaml" in taller.btn_reiniciar.toolTip()
    assert "no se guarda en config.yaml" in prediccion.lbl_parametros.text()

    config = {
        "modelo": {
            "kalman": {"q_nivel": 0.0001, "q_pendiente": 0.00001, "r": 0.001},
            "ridge_alphas": [0.001, 0.01, 1.0],
        }
    }
    estado = estado_alpha(config)
    assert estado["usa_cv"] is True
    assert estado["guardado"] is None
    assert len(estado["candidatos"]) == 3
    assert parametros_desde_config(config)["alpha"] == 0.1

    api.config_recibida.emit({"config": config})
    filas = {
        taller.tabla_config.item(fila, 0).text(): [
            taller.tabla_config.item(fila, columna).text()
            for columna in range(taller.tabla_config.columnCount())
        ]
        for fila in range(taller.tabla_config.rowCount())
    }
    assert filas["Ridge · alpha"][1] == "validación cruzada (3 candidatos)"
    assert "se aplica" in filas["Ridge · alpha"][3]
    assert "alpha" in taller.lbl_config.text().lower()


def test_cursor_marca_muestra_real_y_caja_no_se_corta(ventana, api) -> None:
    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [0.0, 1.0, 2.0],
            "series": {
                "throttle": [10.0, 20.0, 30.0],
                "brake": [100.0, 200.0, 300.0],
            },
        }
    )

    cursor = replay._cursor_comparar
    rect = replay.grafico_comparar.plotItem.sceneBoundingRect()
    cursor.mover(rect.center())

    assert cursor._linea_v.isVisible() and cursor._linea_h.isVisible()
    assert cursor._punto.isVisible() and cursor._texto.isVisible()
    assert cursor.punto_actual[1] == pytest.approx(20.0)

    # Una esquina fuerza a la caja a cambiar de lado; nunca debe salirse.
    esquina = rect.topRight() + QPointF(-3.0, 3.0)
    cursor.mover(esquina)
    caja = cursor._texto.sceneBoundingRect()
    assert caja.left() >= rect.left() - 1
    assert caja.right() <= rect.right() + 1
    assert caja.top() >= rect.top() - 1
    assert caja.bottom() <= rect.bottom() + 1


def test_barra_herramientas_navega_y_no_se_sale_de_los_datos(ventana, api) -> None:
    import pyqtgraph as pg

    api.sesion_activa_recibida.emit(SESION)
    api.canales_recibidos.emit({"canales": CANALES})
    replay = ventana.pestanas.widget(5)
    n = 3000
    api.vuelta_comparar_recibida.emit(
        {
            "lap": 1,
            "t": [float(i) for i in range(n)],
            "series": {"throttle": [float(i % 100) for i in range(n)]},
        }
    )

    contexto = replay.contexto_comparar
    barra = contexto.barra
    vb = replay.grafico_comparar.plotItem.vb
    for control in (
        barra.btn_acercar,
        barra.btn_alejar,
        barra.btn_mover,
        barra.btn_region,
        barra.btn_restablecer,
        barra.btn_ajustar,
        barra.btn_auto,
    ):
        assert control.toolTip()

    for _ in range(8):
        barra.btn_acercar.click()
    inicio, fin = vb.viewRange()[0]
    ancho_zoom = fin - inicio
    assert inicio >= 0.0 and fin <= n - 1
    assert 0.0 < ancho_zoom < n - 1

    for _ in range(8):
        barra.btn_alejar.click()
    inicio, fin = vb.viewRange()[0]
    assert inicio >= 0.0 and fin <= n - 1
    assert fin - inicio > ancho_zoom

    barra.btn_region.click()
    assert vb.state["mouseMode"] == pg.ViewBox.RectMode
    barra.btn_mover.click()
    assert vb.state["mouseMode"] == pg.ViewBox.PanMode

    replay.grafico_comparar.setXRange(10.0, 20.0, padding=0)
    barra.btn_restablecer.click()
    inicio, fin = vb.viewRange()[0]
    assert inicio == pytest.approx(0.0, abs=1)
    assert fin == pytest.approx(n - 1, abs=1)


def test_psd_con_suelo_no_se_ve_plana_pero_conserva_valores(ventana, api) -> None:
    espectro = ventana.pestanas.widget(1)
    api.espectro_recibido.emit(
        {
            "canal": "wheel_slip_fl",
            "lap": 1,
            "freqs": [0.0, 1.0, 2.0, 3.0],
            "psd_limpio_db": [-10.0, -200.0, -200.0, -40.0],
            "psd_crudo_db": [-5.0, -200.0, -200.0, -35.0],
        }
    )

    abajo, arriba = espectro.grafico.plotItem.vb.viewRange()[1]
    assert abajo > -100.0
    assert arriba > abajo
    assert -200.0 in espectro.curva_limpia.getData()[1]

    espectro._cursor.mover(
        espectro.grafico.plotItem.sceneBoundingRect().center()
    )
    assert "-200.00" in espectro._cursor.lectura


def test_robustez_acumula_puntos_y_explica_estados(ventana, api) -> None:
    robustez = ventana.pestanas.widget(4)
    api.robustez_recibida.emit({"snr_db": [10.0], "mae": [0.15]})
    assert len(robustez.curva_snr.getData()[0]) == 1
    assert "SNR:" in robustez.contexto.lbl_rango.text()

    api.robustez_recibida.emit(
        {"snr_db": [-10.0, 0.0], "mae": [0.3, 0.2]}
    )
    assert len(robustez.curva_snr.getData()[0]) == 3

    robustez.spin_snr.setValue(20.0)
    robustez.btn_snr.click()
    assert "Calculando" in robustez.lbl_estado_snr.text()
    assert not robustez.btn_snr.isEnabled()
    assert not robustez.progreso_snr.isHidden()

    api.robustez_recibida.emit({"snr_db": [20.0], "mae": [0.12]})
    x, y = robustez.curva_snr.getData()
    assert len(x) == 4
    assert (20.0, 0.12) in list(zip(x, y))
    assert "Completado" in robustez.lbl_estado_snr.text()
    assert robustez.btn_snr.isEnabled()

    robustez.btn_snr.click()
    api.error_robustez.emit("502 Bad Gateway")
    assert len(robustez.curva_snr.getData()[0]) == 4
    assert "Error al calcular" in robustez.lbl_estado_snr.text()
    assert robustez.btn_snr.isEnabled()


def test_vivo_dibuja_trama_ws_con_cursor_y_navegacion(ventana, api) -> None:
    vivo = ventana.pestanas.widget(6)

    api.estado_vivo.emit("conectado")
    control = api.kwargs["vivo_control"]
    assert control["canales"] == list(CANALES_VIVO)
    assert control["n"] == 500

    tiempos = [0.0, 1.0, 2.0]
    series = {
        "throttle": [0.0, 1.0, 0.5],
        "brake": [1.0, 0.0, 0.5],
        "temp_core_c_fl": [70.0, 71.0, 72.0],
        "temp_core_c_fr": [60.0, 61.0, 62.0],
        "temp_core_c_rl": [50.0, 51.0, 52.0],
        "temp_core_c_rr": [80.0, 81.0, 82.0],
    }
    api.mensaje_vivo.emit(
        {"tipo": "vivo", "ventana": {"t": tiempos, "series": series, "n": 3}}
    )

    assert set(vivo.paneles) == set(CANALES_VIVO)
    for canal, panel in vivo.paneles.items():
        x, y = panel.curva.getData()
        assert x == pytest.approx(tiempos)
        assert y == pytest.approx(series[canal])
        assert panel.contexto.minimapa is None
        assert "Ventana:" in panel.contexto.lbl_rango.text()

    panel = vivo.paneles["temp_core_c_fl"]
    panel._cursor.mover(panel.grafico.plotItem.sceneBoundingRect().center())
    texto = panel._cursor.lectura
    assert "t =" in texto and "°C" in texto

    for control in (
        panel.contexto.barra.btn_acercar,
        panel.contexto.barra.btn_mover,
        panel.contexto.barra.btn_region,
    ):
        assert control.toolTip()


def test_vivo_marca_sin_datos_el_canal_ausente(ventana, api) -> None:
    vivo = ventana.pestanas.widget(6)
    api.mensaje_vivo.emit(
        {
            "tipo": "vivo",
            "ventana": {"t": [0.0, 1.0], "series": {"throttle": [0.0, 1.0]}},
        }
    )

    x, y = vivo.paneles["throttle"].curva.getData()
    assert x == pytest.approx([0.0, 1.0])
    assert y == pytest.approx([0.0, 1.0])

    x_ausente, _ = vivo.paneles["brake"].curva.getData()
    assert x_ausente is None or len(x_ausente) == 0
    assert "sin datos" in vivo.paneles["brake"].grafico.plotItem.titleLabel.text

    # El boton global no falla aunque algun plano no tenga datos.
    vivo._ver_todas_las_ventanas()


def test_vivo_muestra_ruta_y_formatea_el_estado(ventana, api) -> None:
    ventana._cambiar_modo("vivo")
    vivo = ventana.pestanas.widget(6)
    api.vivo_estado_recibido.emit(
        {
            "activo": False,
            "n": 1234,
            "lap": 1,
            "vueltas_cerradas": 1,
            "vueltas_para_predecir": 2,
            "degradacion": {"fl": 0.01, "fr": 0.02, "rl": None, "rr": 0.03},
            "degradacion_media": 0.02,
            "prediccion": {},
            "ruta_csv": r"C:\datos\data\vivo\ac_20260101_120000.csv",
            "tamano_kb": 12.5,
        }
    )

    assert "Muestras: 1234" in vivo.lbl_estado.text()
    assert "Vuelta: 1" in vivo.lbl_estado.text()
    assert "faltan 1 para predecir" in vivo.lbl_estado.text()
    assert "Degradación media: 0.0200" in vivo.lbl_degradacion.text()
    assert "FL 0.010" in vivo.lbl_degradacion.text()
    assert "RR 0.030" in vivo.lbl_degradacion.text()
    assert "faltan 1 vueltas cerradas" in vivo.lbl_prediccion.text()
    assert "data/vivo/ac_20260101_120000.csv" in vivo.lbl_captura.text()
    assert "12.5 KB" in vivo.lbl_captura.text()
    assert vivo.btn_cargar_prediccion.isEnabled()


def test_vivo_carga_la_captura_en_prediccion(ventana, api) -> None:
    ventana._cambiar_modo("vivo")
    vivo = ventana.pestanas.widget(6)
    api.vivo_estado_recibido.emit(
        {
            "activo": False,
            "ruta_csv": r"C:\datos\data\vivo\ac_20260101_120000.csv",
            "tamano_kb": 12.5,
        }
    )
    vivo.btn_cargar_prediccion.click()
    assert api.kwargs["vivo_cargar"] == {"archivo": "ac_20260101_120000.csv"}

    api.vivo_cargado.emit(
        {
            "id": "ac_20260101_120000",
            "nombre": "ac_20260101_120000.csv",
            "n_muestras": 1234,
        }
    )
    assert "cargada en Predicción" in vivo.lbl_captura.text()
    assert "1234 muestras" in vivo.lbl_captura.text()
