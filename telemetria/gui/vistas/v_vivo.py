"""Vista de captura en vivo (Etapa 3).

Endpoints REST:
    POST /api/vivo/iniciar
    POST /api/vivo/detener
    GET  /api/vivo/estado
    GET  /api/vivo/ventana
    GET  /api/vivo/sesiones
    GET  /api/vivo/layout

WebSocket:
    /api/vivo/stream  (empuja JSON tipo "vivo" cada ~100 ms con estado + ventana)

Permite iniciar/detener la captura (modo seco o AC), ver el estado del motor
y el osciloscopio en tiempo real con los datos del WebSocket.
"""

from __future__ import annotations

import math
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from telemetria.gui.cliente_api import ApiClient
from telemetria.gui.etiquetas_canales import etiqueta_canal, unidad_canal
from telemetria.gui.glosario import tooltip
from telemetria.gui.graficas import (
    ContextoZoom,
    CursorGrafico,
    limites_visualizacion,
)
from telemetria.gui.paleta import color_serie
from telemetria.gui.vistas.vista_base import VistaBase, error_amigable

# Los seis planos del osciloscopio en vivo. El WebSocket solo envia los canales
# que se le piden, asi que esta lista es tambien el control que manda la GUI.
CANALES_VIVO = (
    "throttle",
    "brake",
    "temp_core_c_fl",
    "temp_core_c_fr",
    "temp_core_c_rl",
    "temp_core_c_rr",
)


class PanelVivo(QWidget):
    """Un plano del osciloscopio: curva, cursor y navegacion independientes."""

    def __init__(self, canal: str, indice: int, parent=None) -> None:
        super().__init__(parent)
        self.canal = canal
        self.etiqueta = etiqueta_canal(canal)
        self.unidad = unidad_canal(canal)

        self.grafico = pg.PlotWidget()
        self.grafico.setTitle(self.etiqueta)
        self.grafico.setLabel("left", self.unidad or "Valor")
        self.grafico.setLabel("bottom", "Tiempo (s)")
        self.grafico.showGrid(x=True, y=True)
        self.grafico.setToolTip(tooltip("cursor"))
        self.grafico.setMinimumHeight(150)
        self.curva = self.grafico.plot(pen=pg.mkPen(color_serie(indice), width=2))
        self._cursor = CursorGrafico(self.grafico)
        # El usuario pidio cursor y zoom independientes: cada plano tiene su
        # propio ContextoZoom, sin minimapa porque la curva ya es la ventana.
        self.contexto = ContextoZoom(
            self.grafico, rotulo="Ventana", con_minimapa=False
        )
        self.contexto.btn_ver_todo.setText("Ver toda la ventana")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self.grafico)
        lay.addWidget(self.contexto)

    def dibujar(self, tiempos, valores, con_tiempo: bool) -> None:
        """Dibuja una serie y conecta el cursor a sus valores reales."""
        pares: list[tuple[float, float]] = []
        for indice, valor in enumerate(valores):
            try:
                y = float(valor)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(y):
                continue
            if con_tiempo:
                try:
                    x = float(tiempos[indice])
                except (TypeError, ValueError, IndexError):
                    continue
                if not math.isfinite(x):
                    continue
            else:
                x = float(indice)
            pares.append((x, y))
        if not pares:
            self.limpiar()
            return

        x = [par[0] for par in pares]
        y = [par[1] for par in pares]
        self.curva.setData(x, y)
        self.grafico.setTitle(self.etiqueta)
        self._cursor.establecer_datos(
            x,
            {self.etiqueta: y},
            unidades={self.etiqueta: self.unidad} if self.unidad else None,
            formato_x=(
                (lambda valor, _i: f"t = {valor:.3f} s")
                if con_tiempo
                else (lambda valor, _i: f"Muestra {int(round(valor))}")
            ),
        )
        self.contexto.establecer_datos(
            x,
            y,
            unidad="s" if con_tiempo else "",
            y_limites=limites_visualizacion(y),
        )

    def limpiar(self) -> None:
        self.curva.clear()
        self.grafico.setTitle(f"{self.etiqueta} · sin datos")
        self._cursor.establecer_datos([], {})
        self.contexto.establecer_datos([], [])


class VistaVivo(VistaBase):
    """Panel de captura en vivo."""

    def __init__(self, api: ApiClient, parent=None) -> None:
        super().__init__(api, parent)
        self._captura_actual: str | None = None
        self._construir_ui()
        self._conectar_senales()

        self._timer_estado = QTimer(self)
        self._timer_estado.timeout.connect(self.api.vivo_estado)

        self.api.vivo_sesiones()
        self.api.vivo_layout()

    # ------------------------------------------------------------------ UI
    def _construir_ui(self) -> None:
        layout = self._layout

        self.agregar_ayuda(
            "Muestra lo que ocurre ahora mismo. Puedes capturar desde un CSV "
            "(modo seco) o desde Assetto Corsa si está en pista. Al iniciar, "
            "el osciloscopio se llena con los datos del WebSocket."
        )

        grp_control = QGroupBox("Control de captura en vivo")
        lay = QHBoxLayout()

        self.combo_fuente = QComboBox()
        self.combo_fuente.addItems(["seco (CSV)", "ac (Assetto Corsa)"])
        lay.addWidget(QLabel("Fuente:"))
        lay.addWidget(self.combo_fuente)

        self.combo_archivo = QComboBox()
        self.combo_archivo.setMinimumWidth(220)
        lay.addWidget(QLabel("Archivo (modo seco):"))
        lay.addWidget(self.combo_archivo)

        self.btn_iniciar = QPushButton("Iniciar captura")
        self.btn_detener = QPushButton("Detener captura")
        self.btn_detener.setEnabled(False)
        self.btn_cerrar_vuelta = QPushButton("Cerrar vuelta")
        self.btn_cerrar_vuelta.setEnabled(False)
        self.btn_cerrar_vuelta.setToolTip(
            "Cierra la vuelta en curso y avanza el contador de vueltas. "
            "Usar solo si el lap no cambia automaticamente (por ejemplo, si "
            "AC no reporta completedLaps)."
        )
        lay.addWidget(self.btn_iniciar)
        lay.addWidget(self.btn_detener)
        lay.addWidget(self.btn_cerrar_vuelta)
        lay.addStretch()
        grp_control.setLayout(lay)
        layout.addWidget(grp_control)

        grp_estado = QGroupBox("Estado del motor vivo")
        lay_e = QVBoxLayout()

        self.lbl_estado = QLabel("Esperando datos...")
        self.lbl_estado.setWordWrap(True)
        lay_e.addWidget(self.lbl_estado)

        self.lbl_degradacion = QLabel("Degradación: sin datos")
        self.lbl_degradacion.setWordWrap(True)
        lay_e.addWidget(self.lbl_degradacion)

        self.lbl_prediccion = QLabel("Predicción: sin datos")
        self.lbl_prediccion.setWordWrap(True)
        lay_e.addWidget(self.lbl_prediccion)

        self.lbl_captura = QLabel("Captura guardada: (sin captura)")
        self.lbl_captura.setWordWrap(True)
        lay_e.addWidget(self.lbl_captura)

        self.btn_cargar_prediccion = QPushButton("Cargar captura en Predicción")
        self.btn_cargar_prediccion.setEnabled(False)
        self.btn_cargar_prediccion.setToolTip(
            "Procesa el CSV guardado en data/vivo/ y lo deja activo en la "
            "pestaña Predicción."
        )
        lay_e.addWidget(self.btn_cargar_prediccion)

        self.lbl_diagnostico = QLabel("")
        self.lbl_diagnostico.setWordWrap(True)
        lay_e.addWidget(self.lbl_diagnostico)

        self.lbl_layout = QLabel("AC: consultando memoria compartida...")
        self.lbl_layout.setWordWrap(True)
        lay_e.addWidget(self.lbl_layout)
        grp_estado.setLayout(lay_e)
        layout.addWidget(grp_estado)

        grp_osc = QGroupBox(
            "Osciloscopio en tiempo real (WebSocket /api/vivo/stream)"
        )
        lay_o = QVBoxLayout()

        cabecera = QHBoxLayout()
        self.lbl_osc = QLabel("Esperando datos del WebSocket...")
        self.lbl_osc.setWordWrap(True)
        cabecera.addWidget(self.lbl_osc, stretch=1)
        self.btn_ver_todos = QPushButton("Ver todas las ventanas")
        self.btn_ver_todos.setToolTip(tooltip("encuadrar"))
        cabecera.addWidget(self.btn_ver_todos)
        lay_o.addLayout(cabecera)

        # Un plano por canal: acelerador, freno y las cuatro temperaturas de
        # nucleo. El orden de CANALES_VIVO es el orden visual.
        self.paneles: dict[str, PanelVivo] = {}
        for indice, canal in enumerate(CANALES_VIVO):
            panel = PanelVivo(canal, indice)
            self.paneles[canal] = panel
            lay_o.addWidget(panel)

        # Alias del primer plano: mantienen compatibles los nombres que ya
        # usaban la vista de un solo grafico.
        self.grafico = self.paneles[CANALES_VIVO[0]].grafico
        self.curva = self.paneles[CANALES_VIVO[0]].curva
        self._cursor = self.paneles[CANALES_VIVO[0]]._cursor
        self.contexto = self.paneles[CANALES_VIVO[0]].contexto

        grp_osc.setLayout(lay_o)
        layout.addWidget(grp_osc, stretch=1)

        layout.addStretch()

    # ------------------------------------------------------------------ Senales
    def _conectar_senales(self) -> None:
        self.btn_iniciar.clicked.connect(self._iniciar_captura)
        self.btn_detener.clicked.connect(self._detener_captura)
        self.btn_cerrar_vuelta.clicked.connect(self._cerrar_vuelta_actual)
        self.combo_fuente.currentTextChanged.connect(self._on_cambio_fuente)
        self.btn_ver_todos.clicked.connect(self._ver_todas_las_ventanas)
        self.btn_cargar_prediccion.clicked.connect(self._cargar_en_prediccion)

        self.api.vivo_iniciado.connect(self._on_iniciado)
        self.api.error_vivo_iniciar.connect(self._on_error_iniciar)
        self.api.vivo_detenido.connect(self._on_detenido)
        self.api.error_vivo_detener.connect(self._on_error_detener)
        self.api.vivo_cerrar_vuelta_recibido.connect(self._on_cerrar_vuelta_recibido)
        self.api.error_vivo_cerrar_vuelta.connect(self._on_error_cerrar_vuelta)
        self.api.vivo_estado_recibido.connect(self._mostrar_estado)
        self.api.error_vivo_estado.connect(self._on_error_estado)
        self.api.vivo_cargado.connect(self._on_captura_cargada)
        self.api.error_vivo_cargar.connect(self._on_error_carga)

        self.api.estado_vivo.connect(self._on_estado_ws_vivo)
        self.api.mensaje_vivo.connect(self._on_mensaje_vivo)

        # Estas dos senales existian en el cliente pero nadie las conectaba:
        # por eso el combo de archivos y el diagnostico de AC quedaban vacios.
        self.api.vivo_sesiones_recibidas.connect(self._llenar_archivos)
        self.api.error_vivo_sesiones.connect(self._mostrar_error_archivos)
        self.api.vivo_layout_recibido.connect(self._mostrar_layout)
        self.api.error_vivo_layout.connect(self._mostrar_error_layout)

    # ------------------------------------------------------------------ Slots - control de captura
    def _on_cambio_fuente(self, texto: str) -> None:
        es_seco = texto.startswith("seco")
        self.combo_archivo.setEnabled(es_seco)

    def _iniciar_captura(self) -> None:
        fuente = (
            "seco" if self.combo_fuente.currentText().startswith("seco") else "ac"
        )
        archivo = self.combo_archivo.currentText() or None
        if archivo == "(sin capturas)":
            archivo = None
        # Conectar antes de arrancar para no perder las primeras tramas.
        self.api.conectar_vivo()
        self.api.vivo_iniciar(fuente=fuente, archivo=archivo)

    def _detener_captura(self) -> None:
        self.api.vivo_detener()
        self.api.desconectar_vivo()
        self._timer_estado.stop()

    def _on_iniciado(self, datos: dict) -> None:
        self.btn_iniciar.setEnabled(False)
        self.btn_detener.setEnabled(True)
        self.btn_cerrar_vuelta.setEnabled(True)
        self.lbl_estado.setText("Captura iniciada.")
        if isinstance(datos, dict):
            self._actualizar_captura(datos)
        self._timer_estado.start(1000)

    def _on_error_iniciar(self, mensaje: str) -> None:
        self.api.desconectar_vivo()
        self.lbl_estado.setText(f"Error al iniciar: {error_amigable(mensaje)}")

    def _on_detenido(self, datos: dict) -> None:
        self.btn_iniciar.setEnabled(True)
        self.btn_detener.setEnabled(False)
        self.btn_cerrar_vuelta.setEnabled(False)
        self._timer_estado.stop()
        if isinstance(datos, dict) and datos:
            self._mostrar_estado(datos)
            self.lbl_estado.setText(f"{self.lbl_estado.text()} · captura detenida")
        else:
            self.lbl_estado.setText("Captura detenida.")

    def _on_error_detener(self, mensaje: str) -> None:
        self.lbl_estado.setText(f"Error al detener: {mensaje}")

    def _cerrar_vuelta_actual(self) -> None:
        self.btn_cerrar_vuelta.setEnabled(False)
        self.api.vivo_cerrar_vuelta()

    def _on_cerrar_vuelta_recibido(self, datos: dict) -> None:
        self.btn_cerrar_vuelta.setEnabled(True)
        lap_cerrada = datos.get("lap_cerrada", "?")
        lap_actual = datos.get("lap_actual", "?")
        self.lbl_estado.setText(
            f"Vuelta {lap_cerrada} cerrada · vuelta actual: {lap_actual}"
        )
        self.lbl_prediccion.setText("")

    def _on_error_cerrar_vuelta(self, mensaje: str) -> None:
        self.btn_cerrar_vuelta.setEnabled(True)
        self.lbl_estado.setText(f"Error al cerrar vuelta: {error_amigable(mensaje)}")

    # ------------------------------------------------------------------ Slots - estado REST
    @staticmethod
    def _formatear_degradacion(datos: dict) -> str:
        degradacion = datos.get("degradacion") or {}
        media = datos.get("degradacion_media")
        ruedas = []
        for rueda in ("fl", "fr", "rl", "rr"):
            valor = degradacion.get(rueda)
            if isinstance(valor, (int, float)) and math.isfinite(float(valor)):
                ruedas.append(f"{rueda.upper()} {float(valor):.3f}")
        if not isinstance(media, (int, float)) and not ruedas:
            return "Degradación: sin datos"
        cabecera = (
            f"Degradación media: {float(media):.4f}"
            if isinstance(media, (int, float))
            else "Degradación por rueda"
        )
        return f"{cabecera} · {' · '.join(ruedas)}" if ruedas else cabecera

    @staticmethod
    def _formatear_prediccion(datos: dict) -> str:
        prediccion = datos.get("prediccion") or {}
        laps = prediccion.get("laps_pred") or []
        medias = prediccion.get("media") or []
        if not laps or not medias:
            cerradas = int(datos.get("vueltas_cerradas", 0) or 0)
            necesarias = int(datos.get("vueltas_para_predecir", 2) or 2)
            faltan = max(0, necesarias - cerradas)
            return (
                f"Predicción: faltan {faltan} vueltas cerradas "
                f"({cerradas}/{necesarias})"
            )
        inferiores = prediccion.get("banda_inf") or []
        superiores = prediccion.get("banda_sup") or []
        partes = []
        for indice, vuelta in enumerate(laps):
            if indice >= len(medias):
                break
            texto = f"v{vuelta} {float(medias[indice]):.4f}"
            if indice < len(inferiores) and indice < len(superiores):
                texto += (
                    f" ({float(inferiores[indice]):.4f}–"
                    f"{float(superiores[indice]):.4f})"
                )
            partes.append(texto)
        return f"Predicción: {'; '.join(partes)}"

    def _actualizar_captura(self, datos: dict) -> None:
        ruta = datos.get("ruta_csv")
        if not ruta:
            self._captura_actual = None
            self.lbl_captura.setText("Captura guardada: (sin captura)")
            self.btn_cargar_prediccion.setEnabled(False)
            return

        archivo = Path(str(ruta))
        self._captura_actual = archivo.name
        kb = datos.get("tamano_kb")
        tamano = f" · {float(kb):.1f} KB" if isinstance(kb, (int, float)) else ""
        visible = (
            f"data/vivo/{archivo.name}"
            if archivo.parent.name == "vivo"
            else str(archivo)
        )
        prefijo = "Guardando en" if datos.get("activo") else "Captura guardada en"
        self.lbl_captura.setText(f"{prefijo} {visible}{tamano}")
        self.btn_cargar_prediccion.setEnabled(not bool(datos.get("activo")))

    def _mostrar_estado(self, datos: dict) -> None:
        muestras = datos.get("n", datos.get("muestras", 0))
        vuelta = datos.get("lap", datos.get("vuelta", "-"))
        cerradas = int(datos.get("vueltas_cerradas", 0) or 0)
        necesarias = int(datos.get("vueltas_para_predecir", 2) or 2)
        faltan = max(0, necesarias - cerradas)
        aviso = (
            f" · faltan {faltan} para predecir"
            if faltan
            else " · lista para predecir"
        )
        self.lbl_estado.setText(
            f"Muestras: {muestras} | Vuelta: {vuelta} | "
            f"Vueltas cerradas: {cerradas}{aviso}"
        )
        self.lbl_degradacion.setText(self._formatear_degradacion(datos))
        self.lbl_prediccion.setText(self._formatear_prediccion(datos))
        self._actualizar_captura(datos)

        paquetes = datos.get("paquetes_perdidos", 0)
        fs = datos.get("fs_medida", 0)
        errores = datos.get("errores_subs", 0)
        self.lbl_diagnostico.setText(
            f"Paquetes perdidos: {paquetes} | fs medida: {fs} Hz | Errores: {errores}"
        )

    def _cargar_en_prediccion(self) -> None:
        if not self._captura_actual:
            return
        self.btn_cargar_prediccion.setEnabled(False)
        self.lbl_captura.setText(
            f"Procesando data/vivo/{self._captura_actual} para Predicción..."
        )
        self.api.vivo_cargar(self._captura_actual)

    def _on_captura_cargada(self, datos: dict) -> None:
        self.btn_cargar_prediccion.setEnabled(True)
        nombre = datos.get("nombre") or self._captura_actual or "captura"
        self.lbl_captura.setText(
            f"Captura {nombre} cargada en Predicción · "
            f"{datos.get('n_muestras', 0)} muestras"
        )

    def _on_error_carga(self, mensaje: str) -> None:
        self.btn_cargar_prediccion.setEnabled(bool(self._captura_actual))
        self.lbl_captura.setText(
            f"No se pudo cargar la captura: {error_amigable(mensaje)}"
        )

    def _on_error_estado(self, mensaje: str) -> None:
        self.lbl_estado.setText(f"Error estado: {mensaje}")

    # ------------------------------------------------------------------ Slots - WebSocket de vivo
    def _on_estado_ws_vivo(self, estado: str) -> None:
        if estado == "conectado":
            self.lbl_osc.setText("Recibiendo datos del WebSocket...")
            # El WS arranca con CANALES_DEFECTO. Sin este control la GUI nunca
            # recibe las cuatro temperaturas ni el freno.
            self.api.vivo_control(canales=list(CANALES_VIVO), n=500)
        elif estado == "desconectado":
            self.lbl_osc.setText("WebSocket de vivo: desconectado")
            for panel in self.paneles.values():
                panel.limpiar()

    def _ver_todas_las_ventanas(self) -> None:
        for panel in self.paneles.values():
            panel.contexto.btn_ver_todo.click()

    def _on_mensaje_vivo(self, datos: dict) -> None:
        if datos.get("tipo") != "vivo":
            return

        ventana = datos.get("ventana", {}) or {}
        series = ventana.get("series", {}) or {}
        tiempos = ventana.get("t") or []
        if not series:
            for panel in self.paneles.values():
                panel.limpiar()
            return

        for canal, panel in self.paneles.items():
            valores = series.get(canal)
            if not valores:
                panel.limpiar()
                continue
            con_tiempo = len(tiempos) == len(valores)
            panel.dibujar(tiempos, valores, con_tiempo)

        n = ventana.get("n")
        if n is not None:
            self.lbl_osc.setText(f"Recibiendo datos · última ventana: {n} muestras")
        else:
            self.lbl_osc.setText("Recibiendo datos del WebSocket...")

    def _llenar_archivos(self, sesiones: list) -> None:
        # GET /api/vivo/sesiones devuelve [{"nombre": ..., "kb": ..., ...}],
        # no una lista de strings.
        nombres = []
        for entrada in sesiones if isinstance(sesiones, list) else []:
            nombre = entrada.get("nombre") if isinstance(entrada, dict) else str(entrada)
            if nombre and nombre not in nombres:
                nombres.append(nombre)
        self.combo_archivo.blockSignals(True)
        self.combo_archivo.clear()
        self.combo_archivo.addItems(nombres or ["(sin capturas)"])
        if "sim_test_99.csv" in nombres:
            self.combo_archivo.setCurrentText("sim_test_99.csv")
        self.combo_archivo.blockSignals(False)

    def _mostrar_error_archivos(self, mensaje: str) -> None:
        self.lbl_layout.setText(f"Archivos: {error_amigable(mensaje)}")

    def _mostrar_layout(self, datos: dict) -> None:
        disponible = bool(datos.get("disponible", False))
        layout_ok = bool(datos.get("layout_ok", False))
        estado = "si" if disponible else "no"
        detalle = "" if not datos.get("error") else f" | {datos['error']}"
        self.lbl_layout.setText(
            f"AC publicando: {estado} | layout valido: {'si' if layout_ok else 'no'}"
            f"{detalle}"
        )

    def _mostrar_error_layout(self, mensaje: str) -> None:
        self.lbl_layout.setText(f"AC: {error_amigable(mensaje)}")
