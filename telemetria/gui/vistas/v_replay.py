"""Vista de replay: detalle de una señal y comparador de varias señales.

Endpoint: GET /api/telemetria/vuelta/{lap}

Dos formas de mirar la misma vuelta:
  * Detalle: crudo vs. limpio de una señal, con outliers y KPIs.
  * Comparador: varias señales a la vez sobre el mismo eje temporal.
"""

from __future__ import annotations

from bisect import bisect_left

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from telemetria.gui.cliente_api import ApiClient
from telemetria.gui.etiquetas_canales import (
    descripcion_canal,
    etiqueta_canal,
    filtrar_canales,
    unidad_canal,
)
from telemetria.gui.glosario import tooltip
from telemetria.gui.graficas import ContextoZoom, CursorGrafico
from telemetria.gui.paleta import (
    BORDE_SUAVE,
    PAPEL,
    TEXTO,
    TEXTO_SUAVE,
    color_serie,
)
from telemetria.gui.reduccion import presupuesto_puntos, reducir
from telemetria.gui.vistas.vista_base import VistaBase, error_amigable

PRESETS: dict[str, tuple[str, ...]] = {
    "Acelerador + freno": ("throttle", "brake"),
    "Velocidad + deslizamiento": ("speed_kmh", "wheel_slip_fl"),
    "Temperaturas por rueda": (
        "temp_core_c_fl",
        "temp_core_c_fr",
        "temp_core_c_rl",
        "temp_core_c_rr",
    ),
}

# Senales de control (acelerador, freno, etc.): se dibujan como escalones para
# evitar segmentos verticales artificiales entre muestras.
SENALES_CONTROL = {"throttle", "brake", "gear"}


def _es_senal_control(canal: str) -> bool:
    """Indica si un canal es de control y debe dibujarse como escalon."""
    return canal in SENALES_CONTROL or canal.startswith(("throttle", "brake"))


class VistaReplay(VistaBase):
    """Panel de replay con detalle de señal y comparador multi-señal."""

    def __init__(self, api: ApiClient, parent=None) -> None:
        super().__init__(api, parent)
        self._laps: list[int] = []
        self._canales: list[str] = []
        self._curvas_comparar: dict[str, object] = {}
        self._t_comparar: list[float] = []
        self._x_comparar_visible: list[float] = []
        self._series_comparar: dict[str, list] = {}
        self._y_comparar_visible: dict[str, list] = {}
        self._rangos_comparar: dict[str, tuple[float, float]] = {}
        self._curva_diferencia: object | None = None
        self._x_dibujado: list[float] = []
        self._y_dibujado: dict[str, list] = {}
        self._redibujando = False
        self.escalas_independientes = False
        self._curva_es_control: dict[str, bool] = {}
        self._x_dibujado_por_canal: dict[str, list[float]] = {}
        self._n_original: int = 0
        self._n_lttb: int = 0
        self._n_escalon: int = 0
        self._construir_ui()
        self._cursor_comparar = CursorGrafico(self.grafico_comparar)
        self._cursor_detalle = CursorGrafico(self.grafico)
        self._conectar_senales()
        # Vueltas y canales llegan con sesion_activa_recibida.

    @staticmethod
    def _tarjeta(titulo: str, explicacion: str) -> tuple[QFrame, QLabel]:
        """Crea una tarjeta pequeña; devuelve el marco y su etiqueta de valor."""
        caja = QFrame()
        caja.setStyleSheet(
            f"QFrame {{ background: {PAPEL}; border: 1px solid {BORDE_SUAVE}; "
            f"border-radius: 6px; }}"
        )
        caja.setToolTip(explicacion)
        lay = QVBoxLayout(caja)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(2)

        titulo_label = QLabel(titulo)
        titulo_label.setStyleSheet(f"color: {TEXTO_SUAVE}; font-size: 11px;")
        valor = QLabel("—")
        valor.setStyleSheet(f"color: {TEXTO}; font-size: 16px; font-weight: 600;")
        valor.setToolTip(explicacion)

        lay.addWidget(titulo_label)
        lay.addWidget(valor)
        return caja, valor

    def _limpiar_tarjetas(self) -> None:
        for etiqueta in (
            self.lbl_muestras_validas,
            self.lbl_descartadas,
            self.lbl_calidad,
        ):
            etiqueta.setText("—")

    # ------------------------------------------------------------------ UI
    def _construir_ui(self) -> None:
        layout = self._layout

        self.agregar_ayuda(
            "Mira una vuelta de dos formas. <b>Comparar señales</b> junta "
            "acelerador, freno u otras señales en el mismo eje: mueve el ratón "
            "para leer sus valores, cambia a <b>Progreso de vuelta</b> si "
            "quieres comparar por recorrido, o activa <b>Diferencia A − B</b> "
            "con dos señales. El <b>minimapa</b> de debajo muestra siempre la "
            "vuelta completa y resalta el trozo que estás viendo: si haces "
            "zoom o mueves la región, sabrás dónde estás. <b>Detalle de una "
            "señal</b> muestra la original frente a la filtrada; el amarillo "
            "marca valores descartados. Los ejes indican la magnitud y su "
            "unidad (o 0–1 si normalizas)."
        )

        grp_controles = QGroupBox("Vuelta y señal")
        lay = QHBoxLayout()

        self.combo_lap = QComboBox()
        self.combo_lap.setMinimumWidth(100)
        lay.addWidget(QLabel("Vuelta:"))
        lay.addWidget(self.combo_lap)

        self.combo_canal = QComboBox()
        self.combo_canal.setMinimumWidth(200)
        lay.addWidget(QLabel("Señal:"))
        lay.addWidget(self.combo_canal)

        self.btn_cargar = QPushButton("Cargar vuelta")
        lay.addWidget(self.btn_cargar)
        lay.addSpacing(12)

        lay.addWidget(QLabel("Comparar:"))
        self.btn_preset_group = QButtonGroup(self)
        self.btn_preset_group.setExclusive(False)
        for nombre in PRESETS:
            btn = QToolButton()
            btn.setText(nombre)
            btn.setCheckable(True)
            btn.setToolTip(
                "Selecciona varias senales habituales de una vez. "
                "Tambien puedes marcarlas una a una en la lista de abajo."
            )
            btn.setSizePolicy(
                btn.sizePolicy().horizontalPolicy(), btn.sizePolicy().verticalPolicy()
            )
            btn.clicked.connect(lambda _, n=nombre: self._aplicar_preset_chip(n))
            self.btn_preset_group.addButton(btn)
            lay.addWidget(btn)
        lay.addStretch()
        grp_controles.setLayout(lay)
        layout.addWidget(grp_controles)

        # --- Comparador de señales ---
        grp_comparar = QGroupBox("Comparar señales de la vuelta")
        lay_c = QVBoxLayout()

        self.lista_comparar = QListWidget()
        self.lista_comparar.setMaximumHeight(70)
        self.lista_comparar.setToolTip(
            "Marca las señales que quieres dibujar juntas."
        )
        lay_c.addWidget(self.lista_comparar)

        self.chk_normalizar = QCheckBox("Normalizar cada senal (0–1)")
        self.chk_normalizar.setToolTip(
            "Escala cada curva entre 0 y 1 para comparar su forma. La leyenda "
            "muestra el rango original de cada senal. Los valores originales no "
            "se modifican."
        )

        self.chk_progreso = QCheckBox("Progreso de vuelta (%)")
        self.chk_progreso.setToolTip(tooltip("progreso"))

        self.chk_diferencia = QCheckBox("Diferencia A − B")
        self.chk_diferencia.setToolTip(tooltip("diferencia"))

        self.btn_encuadrar = QPushButton("Ver toda la vuelta")
        self.btn_encuadrar.setToolTip(tooltip("encuadrar"))

        lay_opciones = QHBoxLayout()
        lay_opciones.setSpacing(10)
        for control in (
            self.chk_normalizar,
            self.chk_progreso,
            self.chk_diferencia,
            self.btn_encuadrar,
        ):
            lay_opciones.addWidget(control)
        lay_opciones.addStretch()
        lay_c.addLayout(lay_opciones)

        self.grafico_comparar = pg.PlotWidget()
        self.grafico_comparar.setLabel("left", "Valor")
        self.grafico_comparar.setLabel("bottom", "Tiempo de vuelta (s)")
        self.grafico_comparar.showGrid(x=True, y=True)
        self.grafico_comparar.setTitle("Comparador (elige señales)")
        self._leyenda_comparar = self.grafico_comparar.addLegend()
        self.grafico_comparar.setToolTip(tooltip("cursor"))
        self.grafico_comparar.setMinimumHeight(280)
        lay_c.addWidget(self.grafico_comparar)

        self.lbl_puntos = QLabel("Puntos dibujados: —")
        self.lbl_puntos.setToolTip(tooltip("downsample"))
        lay_c.addWidget(self.lbl_puntos)

        self.contexto_comparar = ContextoZoom(
            self.grafico_comparar,
            rotulo="Viendo",
            on_ver_todo=self._encuadrar_comparacion,
        )
        lay_c.addWidget(self.contexto_comparar)

        grp_comparar.setLayout(lay_c)
        layout.addWidget(grp_comparar, stretch=1)

        # --- Detalle de una señal (comportamiento anterior) ---
        self.grafico = pg.PlotWidget()
        self.grafico.setLabel("left", "Valor")
        self.grafico.setLabel("bottom", "Tiempo de vuelta (s)")
        self.grafico.showGrid(x=True, y=True)
        self.grafico.setTitle("Detalle (sin datos)")

        self.curva_limpia = self.grafico.plot(
            pen=pg.mkPen("g", width=2), name="Filtrada"
        )
        self.curva_cruda = self.grafico.plot(
            pen=pg.mkPen("r", width=1), name="Original"
        )
        self.puntos_outlier = pg.ScatterPlotItem(
            pen=pg.mkPen("y"), brush=pg.mkBrush("y")
        )
        self.grafico.addItem(self.puntos_outlier)
        self.grafico.addLegend()
        self.grafico.setMinimumHeight(320)

        grp_grafico = QGroupBox("Detalle de una senal")
        lay_g = QVBoxLayout()
        lay_g.setContentsMargins(8, 8, 8, 8)
        lay_g.setSpacing(4)
        lay_g.addWidget(self.grafico)
        self.contexto_detalle = ContextoZoom(self.grafico, rotulo="Viendo")
        lay_g.addWidget(self.contexto_detalle)
        grp_grafico.setLayout(lay_g)
        layout.addWidget(grp_grafico, stretch=1)

        grp_calidad = QGroupBox("Calidad de la vuelta")
        lay_k = QHBoxLayout()
        lay_k.setContentsMargins(8, 8, 8, 8)
        lay_k.setSpacing(8)
        caja_validas, self.lbl_muestras_validas = self._tarjeta(
            "Muestras validas", tooltip("vuelta")
        )
        caja_descartadas, self.lbl_descartadas = self._tarjeta(
            "Descartadas", tooltip("outlier")
        )
        caja_calidad, self.lbl_calidad = self._tarjeta(
            "Calidad (%)", tooltip("calidad")
        )
        for caja in (caja_validas, caja_descartadas, caja_calidad):
            caja.setFixedHeight(56)
            lay_k.addWidget(caja)
        lay_k.addStretch()
        grp_calidad.setLayout(lay_k)
        layout.addWidget(grp_calidad)

        self.lbl_kpis = QLabel("Carga una vuelta para ver sus métricas.")
        self.lbl_kpis.setWordWrap(True)
        layout.addWidget(self.lbl_kpis)

        layout.addStretch()

    # ------------------------------------------------------------------ Senales
    def _conectar_senales(self) -> None:
        self.btn_cargar.clicked.connect(self._cargar_vuelta)
        self.combo_lap.currentIndexChanged.connect(self._cargar_vuelta)
        self.combo_lap.currentIndexChanged.connect(self._cargar_comparacion)
        self.combo_canal.currentIndexChanged.connect(self._cargar_vuelta)

        self.lista_comparar.itemChanged.connect(self._on_comparacion_cambiada)
        self.chk_normalizar.toggled.connect(self._cargar_comparacion)
        self.chk_normalizar.toggled.connect(self._al_cambiar_normalizacion)
        self.chk_progreso.toggled.connect(self._actualizar_eje_comparacion)
        self.chk_diferencia.toggled.connect(self._actualizar_diferencia)
        self.btn_encuadrar.clicked.connect(self._encuadrar_comparacion)
        self.grafico_comparar.plotItem.vb.sigRangeChanged.connect(
            self._al_cambiar_rango_comparacion
        )

        self.api.sesion_activa_recibida.connect(self._actualizar_laps)
        self.api.error_sesion_activa.connect(self._mostrar_error_sesion)
        self.api.canales_recibidos.connect(self._actualizar_canales)
        self.api.error_canales.connect(self._mostrar_error_canales)
        self.api.vuelta_recibida.connect(self._dibujar_vuelta)
        self.api.error_vuelta.connect(self._mostrar_error_vuelta)
        self.api.vuelta_comparar_recibida.connect(self._dibujar_comparacion)
        self.api.error_vuelta_comparar.connect(self._mostrar_error_comparacion)
        self.api.sesion_activa_recibida.connect(self._on_sesion_activa)

    # ------------------------------------------------------------------ Slots
    def _on_sesion_activa(self, sesion: dict) -> None:
        """Los laps los actualiza _actualizar_laps; aqui solo canales."""
        self.api.canales()

    def _actualizar_laps(self, sesion: dict) -> None:
        laps = sesion.get("laps", [])
        self._laps = laps if isinstance(laps, list) else []
        self.combo_lap.clear()
        self.combo_lap.addItems([str(l) for l in self._laps])
        if self._laps:
            self._cargar_vuelta()

    def _actualizar_canales(self, datos: dict) -> None:
        brutos = datos.get("canales", [])
        self._canales = filtrar_canales(brutos) if isinstance(brutos, list) else []

        self.combo_canal.blockSignals(True)
        self.combo_canal.clear()
        for canal in self._canales:
            fila = self.combo_canal.count()
            self.combo_canal.addItem(etiqueta_canal(canal), canal)
            self.combo_canal.setItemData(
                fila, descripcion_canal(canal), Qt.ItemDataRole.ToolTipRole
            )
        if "wheel_slip_fl" in self._canales:
            self.combo_canal.setCurrentIndex(
                self.combo_canal.findData("wheel_slip_fl")
            )
        self.combo_canal.blockSignals(False)

        self.lista_comparar.blockSignals(True)
        self.lista_comparar.clear()
        for canal in self._canales:
            item = QListWidgetItem(etiqueta_canal(canal))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, canal)
            item.setToolTip(descripcion_canal(canal))
            self.lista_comparar.addItem(item)
        self.lista_comparar.blockSignals(False)

        self._aplicar_preset("Acelerador + freno")
        if self._laps:
            self._cargar_vuelta()

    # ------------------------------------------------------------ Comparador
    def _aplicar_preset(self, nombre: str) -> None:
        canales = PRESETS.get(nombre)
        if not canales:
            return
        disponibles = [c for c in canales if c in self._canales]
        self.lista_comparar.blockSignals(True)
        for i in range(self.lista_comparar.count()):
            item = self.lista_comparar.item(i)
            marcado = item.data(Qt.ItemDataRole.UserRole) in disponibles
            item.setCheckState(
                Qt.CheckState.Checked if marcado else Qt.CheckState.Unchecked
            )
        self.lista_comparar.blockSignals(False)
        self._cargar_comparacion()
        # Marcar el chip correspondiente si el preset coincide exactamente.
        for btn in self.btn_preset_group.buttons():
            btn.setChecked(btn.text() == nombre)

    def _aplicar_preset_chip(self, nombre: str) -> None:
        """Aplica un preset desde un boton chip de la fila superior."""
        self._aplicar_preset(nombre)
        # Marcar/desmarcar el chip correspondiente
        for btn in self.btn_preset_group.buttons():
            btn.setChecked(btn.text() == nombre)

    def _on_comparacion_cambiada(self, _item: QListWidgetItem | None = None) -> None:
        self._cargar_comparacion()

    def _seleccion_comparar(self) -> list[str]:
        seleccion: list[str] = []
        for i in range(self.lista_comparar.count()):
            item = self.lista_comparar.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                canal = item.data(Qt.ItemDataRole.UserRole)
                if canal:
                    seleccion.append(canal)
        return seleccion

    def _cargar_comparacion(self) -> None:
        if not self._laps:
            return
        texto = self.combo_lap.currentText()
        if not texto.isdigit():
            return
        canales = self._seleccion_comparar()
        if not canales:
            self._limpiar_comparacion()
            self.grafico_comparar.setTitle("Comparador (elige señales)")
            return
        self.api.vuelta_comparar(
            lap=int(texto),
            canales=canales,
            crudo=False,
            max_puntos=presupuesto_puntos(self.grafico_comparar.width()),
        )

    @staticmethod
    def _etiqueta_y(canales: list[str], normalizar: bool) -> str:
        if normalizar:
            return "Valor normalizado (0–1)"
        unidades = []
        for canal in canales:
            unidad = unidad_canal(canal)
            if unidad and unidad not in unidades:
                unidades.append(unidad)
        if not unidades:
            return "Valor (sin unidad declarada)"
        if len(unidades) == 1:
            return f"Valor ({unidades[0]})"
        return "Valor (" + ", ".join(unidades) + ") · normaliza para comparar"

    # 🐴: un solo sitio para ejes, minimapa y encuadre del comparador: antes
    # _dibujar_comparacion y _actualizar_eje_comparacion repetían lo mismo.
    def _etiquetas_ejes_comparar(self, canales) -> None:
        normalizar = self.chk_normalizar.isChecked()
        self.grafico_comparar.setLabel(
            "left",
            self._etiqueta_y(list(canales), normalizar),
        )
        self.grafico_comparar.setLabel(
            "bottom",
            "Progreso de vuelta (%)"
            if self.chk_progreso.isChecked()
            else "Tiempo de vuelta (s)",
        )

    def _contexto_datos_comparar(self, canales) -> None:
        self.contexto_comparar.establecer_datos(
            self._x_comparar_visible,
            self._y_comparar_visible.get(canales[0], []),
            unidad="%" if self.chk_progreso.isChecked() else "s",
            series=[self._y_comparar_visible.get(c, []) for c in canales[1:]],
        )

    def _encuadrar_x_comparar(self) -> None:
        if not self._x_comparar_visible:
            return
        self.grafico_comparar.setXRange(
            min(self._x_comparar_visible),
            max(self._x_comparar_visible),
            padding=0.02,
        )

    def _limpiar_comparacion(self) -> None:
        for curva in list(self._curvas_comparar.values()):
            if self._leyenda_comparar is not None:
                self._leyenda_comparar.removeItem(curva)
            self.grafico_comparar.removeItem(curva)
        self._curvas_comparar.clear()
        self._curva_es_control.clear()
        self._x_dibujado_por_canal.clear()
        self._series_comparar.clear()
        self._y_comparar_visible.clear()
        self._rangos_comparar.clear()
        self._t_comparar = []
        self._x_comparar_visible = []
        self._x_dibujado = []
        self._y_dibujado = {}
        self._n_original = 0
        self._n_lttb = 0
        self._n_escalon = 0
        if hasattr(self, "lbl_puntos"):
            self.lbl_puntos.setText("Puntos dibujados: —")
        if hasattr(self, "contexto_comparar"):
            self.contexto_comparar.establecer_datos([], [])
        self._actualizar_diferencia()
        self._actualizar_cursor_comparar()
        self._ocultar_cursor()

    @staticmethod
    def _normalizar(valores: list) -> list[float]:
        numeros = [v for v in valores if v is not None]
        if not numeros:
            return [0.0 for _ in valores]
        minimo, maximo = min(numeros), max(numeros)
        if maximo == minimo:
            return [0.5 for _ in valores]
        return [
            (float(v) - minimo) / (maximo - minimo) if v is not None else 0.0
            for v in valores
        ]

    @staticmethod
    def _fmt(valor) -> str:
        if valor is None:
            return "—"
        try:
            return f"{float(valor):.2f}"
        except (TypeError, ValueError):
            return str(valor)

    def _nombre_serie(self, canal: str, normalizar: bool) -> str:
        nombre = etiqueta_canal(canal)
        if not normalizar:
            return nombre
        rango = self._rangos_comparar.get(canal)
        if rango:
            return f"{nombre} ({rango[0]:.2f}–{rango[1]:.2f})"
        return nombre

    def _x_para_comparar(self, t: list) -> list[float]:
        if not self.chk_progreso.isChecked() or len(t) < 2:
            return [float(x) if x is not None else 0.0 for x in t]
        inicio, fin = float(t[0]), float(t[-1])
        span = fin - inicio
        if span <= 0:
            return [0.0 for _ in t]
        return [100.0 * (float(x) - inicio) / span for x in t]

    def _y_para_comparar(self, canal: str) -> list[float]:
        valores = self._series_comparar.get(canal, [])
        if self.chk_normalizar.isChecked():
            return self._normalizar(valores)
        return [float(v) if v is not None else 0.0 for v in valores]

    def _al_cambiar_rango_comparacion(self, *_args) -> None:
        """Al hacer zoom se redibuja solo el rango visible, sin otra petición."""
        if not self._redibujando:
            self._redibujar_curvas_comparar()

    def _redibujar_curvas_comparar(self) -> None:
        if (
            self._redibujando
            or not self._x_comparar_visible
            or not self._curvas_comparar
        ):
            return
        self._redibujando = True
        try:
            x_min, x_max = self.grafico_comparar.plotItem.vb.viewRange()[0]
            if not x_max > x_min:
                x_min, x_max = (
                    min(self._x_comparar_visible),
                    max(self._x_comparar_visible),
                )
            ini = max(0, bisect_left(self._x_comparar_visible, x_min) - 1)
            fin = min(
                len(self._x_comparar_visible),
                bisect_left(self._x_comparar_visible, x_max) + 1,
            )
            if fin - ini < 2:
                ini, fin = 0, len(self._x_comparar_visible)

            # x_reducido es la referencia inmutable: nunca se modifica.
            x_reducido, _, indices = reducir(
                self._x_comparar_visible[ini:fin],
                {
                    canal: self._series_comparar[canal][ini:fin]
                    for canal in self._curvas_comparar
                },
                presupuesto_puntos(self.grafico_comparar.width(), factor=2),
            )
            n_lttb = len(x_reducido)

            for canal, curva in self._curvas_comparar.items():
                y_vals = [
                    self._y_comparar_visible[canal][ini + i] for i in indices
                ]
                if self._curva_es_control.get(canal, False):
                    # Efecto escalon manual: coordenadas propias por señal.
                    x_step, y_step = [], []
                    for j in range(len(x_reducido) - 1):
                        x_step.extend([x_reducido[j], x_reducido[j + 1]])
                        y_step.extend([y_vals[j], y_vals[j]])
                    x_step.append(x_reducido[-1])
                    y_step.append(y_vals[-1])
                    self._x_dibujado_por_canal[canal] = x_step
                    self._y_dibujado[canal] = y_step
                    curva.setData(x_step, y_step)
                    self._n_escalon += len(x_step) - n_lttb
                else:
                    self._x_dibujado_por_canal[canal] = x_reducido
                    self._y_dibujado[canal] = y_vals
                    curva.setData(x_reducido, y_vals)

            self._x_dibujado = x_reducido
            self._n_original = len(self._x_comparar_visible)
            self._n_lttb = n_lttb
            self.lbl_puntos.setText(
                f"Original: {self._n_original} · "
                f"LTTB: {self._n_lttb} · "
                f"escalon extra: {self._n_escalon}"
            )
            self._actualizar_diferencia()
            self._ocultar_cursor()
        finally:
            self._redibujando = False

    def _al_cambiar_normalizacion(self, _marcado=None) -> None:
        """La etiqueta y el cursor cambian al instante; datos aparte."""
        self._etiquetas_ejes_comparar(self._series_comparar)
        self._actualizar_cursor_comparar()

    def _actualizar_eje_comparacion(self) -> None:
        self._etiquetas_ejes_comparar(self._series_comparar)
        if not self._series_comparar:
            return
        self._x_comparar_visible = self._x_para_comparar(self._t_comparar)
        canales = list(self._series_comparar)
        # Primero se fijan los límites de la nueva unidad (s o %); si se
        # reencuadra antes, el rango viejo recorta los datos al redibujar.
        self._contexto_datos_comparar(canales)
        self._encuadrar_x_comparar()
        self._redibujar_curvas_comparar()
        self._actualizar_cursor_comparar()

    def _actualizar_diferencia(self, _marcado=None) -> None:
        if self._curva_diferencia is not None:
            if self._leyenda_comparar is not None:
                self._leyenda_comparar.removeItem(self._curva_diferencia)
            self.grafico_comparar.removeItem(self._curva_diferencia)
            self._curva_diferencia = None
        if not self.chk_diferencia.isChecked():
            return

        canales = list(self._series_comparar)
        if len(canales) != 2:
            return

        a_canal, b_canal = canales[0], canales[1]
        # Rejilla temporal comun: X originales (sin duplicados de escalon).
        x_comun = np.asarray(self._x_comparar_visible, dtype=float)
        ya_step = np.asarray(self._y_dibujado.get(a_canal, []), dtype=float)
        xa_step = np.asarray(
            self._x_dibujado_por_canal.get(a_canal, x_comun), dtype=float
        )
        yb_step = np.asarray(self._y_dibujado.get(b_canal, []), dtype=float)
        xb_step = np.asarray(
            self._x_dibujado_por_canal.get(b_canal, x_comun), dtype=float
        )
        if x_comun.size < 2 or ya_step.size < 2 or yb_step.size < 2:
            return

        # Filtrar puntos finitos de la rejilla.
        m = np.isfinite(x_comun)
        x_comun = x_comun[m]

        # Interpolar ambas series escalonadas sobre la rejilla comun.
        ya_en_x = np.interp(x_comun, xa_step, ya_step)
        yb_en_x = np.interp(x_comun, xb_step, yb_step)
        diferencia = ya_en_x - yb_en_x

        self._curva_diferencia = self.grafico_comparar.plot(
            x_comun,
            diferencia,
            pen=pg.mkPen(TEXTO_SUAVE, width=1, style=Qt.PenStyle.DashLine),
            name="Diferencia A − B",
        )

    def _encuadrar_comparacion(self) -> None:
        self._encuadrar_x_comparar()
        self.grafico_comparar.enableAutoRange(axis="y")
        self._ocultar_cursor()

    def _formato_x_comparar(self, x: float, i: int) -> str:
        if self.chk_progreso.isChecked():
            t = self._t_comparar[i] if i < len(self._t_comparar) else x
            return f"{x:.1f} % de vuelta · t = {self._fmt(t)} s"
        return f"t = {self._fmt(x)} s"

    def _actualizar_cursor_comparar(self) -> None:
        """Entrega al cursor los valores vigentes (crudos o normalizados)."""
        n = len(self._x_comparar_visible)
        if not n or not self._series_comparar:
            self._cursor_comparar.establecer_datos([], {})
            return
        normalizar = self.chk_normalizar.isChecked()
        series: dict[str, list] = {}
        unidades: dict[str, str] = {}
        detalles: dict[str, list[str]] = {}
        for canal, valores in self._series_comparar.items():
            nombre = etiqueta_canal(canal)
            y_visible = list(self._y_comparar_visible.get(canal, []))[:n]
            series[nombre] = y_visible
            if normalizar:
                unidades[nombre] = "0–1"
                detalles[nombre] = [
                    f"original {self._fmt(v)}" for v in list(valores)[:n]
                ]
            else:
                unidades[nombre] = unidad_canal(canal)
        self._cursor_comparar.establecer_datos(
            self._x_comparar_visible,
            series,
            unidades=unidades,
            detalles=detalles,
            formato_x=self._formato_x_comparar,
        )

    def _ocultar_cursor(self) -> None:
        self._cursor_comparar.ocultar()

    def _dibujar_comparacion(self, datos: dict) -> None:
        t = list(datos.get("t") or [])
        series = datos.get("series") or {}
        normalizar = self.chk_normalizar.isChecked()
        canales = [c for c in self._seleccion_comparar() if c in series]
        self._limpiar_comparacion()
        if not canales:
            self.grafico_comparar.setTitle("Comparador (elige señales)")
            return

        longitud = min([len(t)] + [len(series[c]) for c in canales])
        t = t[:longitud]
        self._t_comparar = t
        self._x_comparar_visible = self._x_para_comparar(t)

        for indice, canal in enumerate(canales):
            valores = list(series[canal])[:longitud]
            self._series_comparar[canal] = valores
            numeros = [float(v) for v in valores if v is not None]
            if numeros:
                self._rangos_comparar[canal] = (min(numeros), max(numeros))
            self._y_comparar_visible[canal] = self._y_para_comparar(canal)
            curva = self.grafico_comparar.plot(
                [],
                [],
                pen=pg.mkPen(color_serie(indice), width=2),
                name=self._nombre_serie(canal, normalizar),
            )
            self._curvas_comparar[canal] = curva
            self._curva_es_control[canal] = _es_senal_control(canal)

        self._etiquetas_ejes_comparar(canales)
        self.grafico_comparar.setTitle(
            f"Vuelta {datos.get('lap', '?')} · {len(canales)} señales"
        )
        # Los límites del minimapa se fijan antes del encuadre para que el
        # padding no saque la vista del rango real de la vuelta.
        self._contexto_datos_comparar(canales)
        self._encuadrar_x_comparar()
        self._redibujar_curvas_comparar()
        self._actualizar_cursor_comparar()

    def _mostrar_error_comparacion(self, mensaje: str) -> None:
        self.grafico_comparar.setTitle(error_amigable(mensaje))

    # ------------------------------------------------------------ Detalle
    def _cargar_vuelta(self) -> None:
        if not self._laps:
            return
        texto = self.combo_lap.currentText()
        if not texto.isdigit():
            return
        lap = int(texto)
        canal = self.combo_canal.currentData()
        # Nunca mandar texto de error como parámetro de la URL: el backend
        # respondería 400 en vez de dibujar la señal elegida.
        canales_str = canal if canal in self._canales else None
        self.api.vuelta(
            lap=lap,
            canales=canales_str,
            crudo=True,
            max_puntos=presupuesto_puntos(self.grafico.width()),
        )

    def _actualizar_eje_detalle(self, canal: str) -> None:
        self.grafico.setLabel("left", f"Valor ({unidad_canal(canal)})")

    def _dibujar_vuelta(self, datos: dict) -> None:
        t = datos.get("t", [])
        series = datos.get("series", {})
        crudo = datos.get("crudo")
        outliers = datos.get("outliers", {})
        kpis = datos.get("kpis", {})

        if series:
            nombre_canal = next(iter(series))
            valores = list(series[nombre_canal])
            crudo_valores = list((crudo or {}).get(nombre_canal, []))
            longitud = min(
                [len(t), len(valores)]
                + ([len(crudo_valores)] if crudo_valores else [])
            )
            t_recorte = list(t)[:longitud]
            valores = valores[:longitud]
            crudo_valores = crudo_valores[:longitud]

            _, dibujadas, indices = reducir(
                t_recorte,
                {nombre_canal: valores},
                presupuesto_puntos(self.grafico.width(), factor=2),
            )
            x_original = [t_recorte[i] for i in indices]
            y_limpio_arr = np.asarray(dibujadas[nombre_canal], dtype=float)

            # Senales de control (acelerador, freno) se dibujan como escalones
            # para evitar segmentos verticales artificiales entre muestras.
            es_control = _es_senal_control(nombre_canal)
            if es_control:
                x_step, y_step = [], []
                for j in range(len(x_original) - 1):
                    x_step.extend([x_original[j], x_original[j + 1]])
                    y_step.extend([y_limpio_arr[j], y_limpio_arr[j]])
                x_step.append(x_original[-1])
                y_step.append(y_limpio_arr[-1])
                x_dibujado = x_step
                y_dibujado = np.asarray(y_step)
            else:
                x_dibujado = x_original
                y_dibujado = y_limpio_arr

            mask = np.isfinite(y_dibujado)
            if mask.any():
                self.curva_limpia.setData(np.array(x_dibujado)[mask], y_dibujado[mask])
            else:
                self.curva_limpia.clear()

            if crudo_valores:
                y_crudo_arr = np.asarray([crudo_valores[i] for i in indices], dtype=float)
                if es_control:
                    yc_step = []
                    for j in range(len(y_crudo_arr) - 1):
                        yc_step.extend([y_crudo_arr[j], y_crudo_arr[j]])
                    yc_step.append(y_crudo_arr[-1])
                    y_crudo_arr = np.asarray(yc_step)
                mask_crudo = np.isfinite(y_crudo_arr)
                if mask_crudo.any():
                    self.curva_cruda.setData(np.array(x_dibujado)[mask_crudo], y_crudo_arr[mask_crudo])
                else:
                    self.curva_cruda.clear()
            else:
                self.curva_cruda.clear()

            posiciones = {int(i): j for j, i in enumerate(indices)}
            xs, ys = [], []
            for i in outliers.get(nombre_canal, []):
                j = posiciones.get(int(i))
                if j is not None:
                    xs.append(x_original[j])
                    ys.append(y_limpio_arr[j])
            if xs:
                xs_arr = np.asarray(xs, dtype=float)
                ys_arr = np.asarray(ys, dtype=float)
                mask_out = np.isfinite(xs_arr) & np.isfinite(ys_arr)
                if mask_out.any():
                    self.puntos_outlier.setData(xs_arr[mask_out], ys_arr[mask_out])
                else:
                    self.puntos_outlier.clear()
            else:
                self.puntos_outlier.clear()

            self.grafico.setTitle(
                f"Vuelta {datos.get('lap', '?')} · "
                f"{etiqueta_canal(nombre_canal)} · {datos.get('sesion', '?')}"
            )
            self._actualizar_eje_detalle(nombre_canal)
            y_limpio_clean = np.asarray(dibujadas[nombre_canal], dtype=float)
            mask_limpio = np.isfinite(y_limpio_clean)
            x_limpio_clean = np.array(x_original)[mask_limpio]
            y_limpio_clean = y_limpio_clean[mask_limpio]

            y_crudo_clean = None
            if crudo_valores:
                y_crudo_arr = np.asarray([crudo_valores[i] for i in indices], dtype=float)
                mask_crudo = np.isfinite(y_crudo_arr)
                if mask_crudo.any():
                    y_crudo_clean = y_crudo_arr[mask_crudo]

            self.contexto_detalle.establecer_datos(
                x_limpio_clean.tolist(),
                y_limpio_clean.tolist(),
                unidad="s",
                series=[y_crudo_clean.tolist()] if y_crudo_clean is not None else [],
            )
            series_cursor = {"Filtrada": y_limpio_clean.tolist()}
            if y_crudo_clean is not None:
                series_cursor["Original"] = y_crudo_clean.tolist()
            self._cursor_detalle.establecer_datos(
                x_limpio_clean.tolist(),
                series_cursor,
                unidades={
                    nombre: unidad_canal(nombre_canal) for nombre in series_cursor
                },
                formato_x=lambda x, _i: f"t = {x:.2f} s",
            )
        else:
            self.contexto_detalle.establecer_datos([], [])
            self._cursor_detalle.establecer_datos([], {})

        # Las KPIs describen la vuelta completa, no los puntos dibujados.
        total = int(datos.get("n_total") or kpis.get("n_vuelta") or 0)
        n_invalidos = int(kpis.get("n_invalidos", 0))
        outliers_total = kpis.get("outliers_total", 0)
        if total:
            validas = max(total - n_invalidos, 0)
        else:
            valido = datos.get("valido") or []
            total = len(valido)
            validas = sum(1 for v in valido if v)
        calidad = (100.0 * validas / total) if total else 0.0

        self.lbl_muestras_validas.setText(str(validas))
        self.lbl_descartadas.setText(str(outliers_total))
        self.lbl_calidad.setText(f"{calidad:.1f} %")
        self.lbl_kpis.setText("Métricas de la vuelta cargadas.")

    def _mostrar_error_sesion(self, mensaje: str) -> None:
        self._limpiar_tarjetas()
        self.lbl_kpis.setText(error_amigable(mensaje))

    def _mostrar_error_canales(self, mensaje: str) -> None:
        self._canales = []
        self.combo_canal.blockSignals(True)
        self.combo_canal.clear()
        self.combo_canal.blockSignals(False)
        self.lista_comparar.clear()
        self._limpiar_tarjetas()
        self.lbl_kpis.setText(error_amigable(mensaje))

    def _mostrar_error_vuelta(self, mensaje: str) -> None:
        self.grafico.setTitle(error_amigable(mensaje))
        self.curva_limpia.clear()
        self.curva_cruda.clear()
        self.contexto_detalle.establecer_datos([], [])
        self._cursor_detalle.establecer_datos([], {})
        self._limpiar_tarjetas()
        self.lbl_kpis.setText(error_amigable(mensaje))
