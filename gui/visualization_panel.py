"""The visualization surface on the HUD, and its telemetry panel.

The central stage shows the picture. The peripheral panel shows what the
picture is doing: the live numbers, the sliders the visualization offers
and the objects in the scene, each one clickable so a part can be isolated
without saying a word.

Both widgets live on the Qt thread. The picture arrives as JPEG bytes over
the runtime's frame channel; the state arrives as a plain dataclass. A
timer on the Qt thread picks both up, so nothing here touches a worker
thread and nothing in core/visualization knows that Qt exists.
"""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

from gui.style import btn_css, hud_font, mono_font, px_font
from gui.theme import C
from gui.widgets import HoloPanel

_MIN_W, _MAX_W = 320, 1600
_MIN_H, _MAX_H = 240, 900


def _button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setStyleSheet(btn_css("dim"))
    btn.setFont(hud_font(8))
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


class VisualizationSurface(QWidget):
    """The picture the browser is producing, and a way to touch it."""

    def __init__(self, runtime=None, parent=None):
        super().__init__(parent)
        self._runtime = runtime
        self._image = QImage()
        self._down = False
        self.setMinimumSize(_MIN_W, _MIN_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(
            f"QWidget {{ background: {C.BG}; border: 1px solid {C.BORDER}; }}"
        )
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(40)

    # -- the picture ------------------------------------------------------

    def set_runtime(self, runtime) -> None:
        self._runtime = runtime
        self._image = QImage()

    def set_frame(self, jpeg: bytes) -> bool:
        image = QImage()
        if not jpeg or not image.loadFromData(jpeg, "JPEG"):
            return False
        self._image = image
        self.update()
        return True

    def _poll(self) -> None:
        runtime = self._runtime
        if runtime is None:
            return
        frame = runtime.take_frame()
        if frame:
            self.set_frame(frame)

    def _fit_rect(self) -> QRectF:
        if self._image.isNull():
            return QRectF()
        iw, ih = self._image.width(), self._image.height()
        if iw <= 0 or ih <= 0:
            return QRectF()
        scale = min(self.width() / iw, self.height() / ih)
        w, h = iw * scale, ih * scale
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(C.BG))
        rect = self._fit_rect()
        if rect.isEmpty():
            painter.setPen(QPen(QColor(C.TEXT_DIM), 1))
            painter.setFont(px_font(13, spacing=2.0))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             "NO VISUALIZATION")
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(rect, self._image, QRectF(self._image.rect()))
        painter.setPen(QPen(QColor(C.BORDER), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.end()

    # -- touching the page ------------------------------------------------

    def _to_page(self, pos: QPointF) -> tuple:
        rect = self._fit_rect()
        if rect.isEmpty() or rect.width() <= 0:
            return (0.0, 0.0)
        image = self._image
        ix = (pos.x() - rect.left()) * (image.width() / rect.width())
        iy = (pos.y() - rect.top()) * (image.height() / rect.height())
        if self._runtime is not None:
            vw, vh = self._runtime.viewport
        else:
            vw, vh = image.width(), image.height()
        return (ix * vw / max(1, image.width()),
                iy * vh / max(1, image.height()))

    def _button_name(self, button) -> str:
        if button == Qt.MouseButton.RightButton:
            return "right"
        if button == Qt.MouseButton.MiddleButton:
            return "middle"
        return "left"

    def mousePressEvent(self, event) -> None:
        if self._runtime is None:
            return
        x, y = self._to_page(event.position())
        self._down = True
        self._runtime.input_event("down", x, y,
                                  self._button_name(event.button()))
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._runtime is None:
            return
        x, y = self._to_page(event.position())
        self._runtime.input_event("move", x, y,
                                  self._button_name(event.button()))
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._runtime is None:
            return
        x, y = self._to_page(event.position())
        self._down = False
        self._runtime.input_event("up", x, y,
                                  self._button_name(event.button()))
        event.accept()

    def wheelEvent(self, event) -> None:
        if self._runtime is None:
            return
        x, y = self._to_page(event.position())
        delta = event.angleDelta().y() or event.pixelDelta().y()
        self._runtime.input_event("wheel", x, y, "left", int(delta))
        event.accept()

    def keyPressEvent(self, event) -> None:
        if self._runtime is None:
            return
        key = event.key()
        names = {
            Qt.Key.Key_Space: "Space",
            Qt.Key.Key_Escape: "Escape",
            Qt.Key.Key_R: "r",
            Qt.Key.Key_P: "p",
        }
        name = names.get(key)
        if name:
            self._runtime.input_event("key", 0, 0, "left", 0, name)
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._runtime is None:
            return
        width = max(_MIN_W, min(_MAX_W, self.width()))
        height = max(_MIN_H, min(_MAX_H, self.height()))
        self._runtime.resize(width, height)


class VisualizationTelemetryPanel(HoloPanel):
    """What the visualization is doing: numbers, sliders and objects."""

    def __init__(self, runtime=None, parent=None):
        super().__init__("TELEMETRY", "", parent=parent)
        self._runtime = runtime
        self._shape = ""
        # The state of the engineering controls, so the panel and the
        # scene never argue about what is switched on.
        self._section_on = False
        self._axis = "z"
        self._updating = False
        self._labels_on = True
        self._paused = False

        self._status = QLabel("No visualization running")
        self._status.setWordWrap(True)
        self._status.setFont(px_font(12))
        self._status.setStyleSheet(f"color: {C.TEXT};")
        self.body.addWidget(self._status)

        self._view_title = QLabel("VIEW")
        self._view_title.setFont(hud_font(8, QFont.Weight.Bold))
        self._view_title.setStyleSheet(f"color: {C.PRI_DIM};")
        self.body.addWidget(self._view_title)

        self._view_box = QVBoxLayout()
        self._view_box.setSpacing(4)
        self.body.addLayout(self._view_box)
        self._build_view()

        self._metrics = QLabel("")
        self._metrics.setFont(mono_font(8))
        self._metrics.setStyleSheet(f"color: {C.TEXT_DIM};")
        self.body.addWidget(self._metrics)

        self._telemetry_title = QLabel("LIVE DATA")
        self._telemetry_title.setFont(hud_font(8, QFont.Weight.Bold))
        self._telemetry_title.setStyleSheet(f"color: {C.PRI_DIM};")
        self.body.addWidget(self._telemetry_title)

        self._telemetry_box = QVBoxLayout()
        self._telemetry_box.setSpacing(2)
        self.body.addLayout(self._telemetry_box)

        self._params_title = QLabel("PARAMETERS")
        self._params_title.setFont(hud_font(8, QFont.Weight.Bold))
        self._params_title.setStyleSheet(f"color: {C.PRI_DIM};")
        self.body.addWidget(self._params_title)

        self._params_box = QVBoxLayout()
        self._params_box.setSpacing(2)
        self.body.addLayout(self._params_box)

        self._scene_title = QLabel("ASSEMBLY")
        self._scene_title.setFont(hud_font(8, QFont.Weight.Bold))
        self._scene_title.setStyleSheet(f"color: {C.PRI_DIM};")
        self.body.addWidget(self._scene_title)

        self._scene_box = QVBoxLayout()
        self._scene_box.setSpacing(2)
        self.body.addLayout(self._scene_box)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(300)

    def set_runtime(self, runtime) -> None:
        self._runtime = runtime
        self._shape = ""
        self._clear(self._telemetry_box)
        self._clear(self._params_box)
        self._clear(self._scene_box)
        self._updating = True
        try:
            self._explode.setValue(0)
            self._explode_read.setText("0%")
            self._cutpos.setValue(0)
            self._cut_read.setText("0.00")
        finally:
            self._updating = False

    @staticmethod
    def _clear(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _poll(self) -> None:
        runtime = self._runtime
        if runtime is None:
            return
        state = runtime.state
        self.set_code(str(state.engine or "").upper()[:8])
        status = str(state.status_text or state.message
                        or state.status or "idle")
        if not state.playing:
            status += "  (paused)"
        writer = str(getattr(state, "writer", "") or "")
        if writer:
            # Which model wrote this scene. A scene written by one model
            # and a scene written by another are not the same thing, and
            # the panel must not imply otherwise.
            status += "  ·  " + writer
        self._status.setText(status)

        telemetry = list(state.telemetry or [])
        signature = "t:" + "|".join(
            str(item.get("name")) for item in telemetry
            if isinstance(item, dict))
        if signature != self._shape:
            self._shape = signature
            self._clear(self._telemetry_box)
            for item in telemetry:
                if not isinstance(item, dict):
                    continue
                row = QHBoxLayout()
                name = QLabel(str(item.get("name") or "")[:22])
                name.setFont(mono_font(8))
                name.setStyleSheet(f"color: {C.TEXT_MED};")
                row.addWidget(name, 1)
                value = QLabel("")
                value.setFont(mono_font(9, QFont.Weight.Bold))
                value.setStyleSheet(f"color: {C.TEXT};")
                value.setAlignment(Qt.AlignmentFlag.AlignRight)
                row.addWidget(value)
                self._telemetry_box.addLayout(row)
                item["_label"] = value

        for item in telemetry:
            if isinstance(item, dict) and "_label" in item:
                unit = str(item.get("unit") or "")
                raw = item.get("value")
                try:
                    shown = ("%g" % float(raw))
                except (TypeError, ValueError):
                    shown = str(raw)
                item["_label"].setText(shown + (" " + unit if unit else ""))

        self._refresh_params(state)
        self._refresh_scene(state)
        self._sync_view(state)
        self._refresh_metrics(state)

    # -- the engineering controls ----------------------------------------

    def _build_view(self) -> None:
        """The controls that drive the scene itself.

        Everything here sends a command to the running scene, so these
        work on whatever is actually on the stage.
        """
        box = self._view_box

        row = QHBoxLayout()
        row.addWidget(self._caption("Explode"))
        self._explode = self._slider(0, 100)
        self._explode.valueChanged.connect(self._explode_moved)
        row.addWidget(self._explode, 1)
        self._explode_read = self._readout("0%")
        row.addWidget(self._explode_read)
        box.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._caption("Section"))
        self._cut = _button("CUT")
        self._cut.setFixedWidth(34)
        self._cut.clicked.connect(self._section_toggled)
        row.addWidget(self._cut)
        self._axis_buttons = {}
        for axis in ("X", "Y", "Z"):
            btn = _button(axis)
            btn.setFixedWidth(26)
            btn.clicked.connect(
                lambda _checked=False, a=axis.lower(): self._section_axis(a))
            self._axis_buttons[axis.lower()] = btn
            row.addWidget(btn)
        row.addStretch(1)
        box.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._caption("Cut at"))
        self._cutpos = self._slider(-100, 100)
        self._cutpos.valueChanged.connect(self._section_moved)
        row.addWidget(self._cutpos, 1)
        self._cut_read = self._readout("0.00")
        row.addWidget(self._cut_read)
        box.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._caption("Quality"))
        self._quality_buttons = {}
        for name in ("LOW", "MED", "HIGH"):
            btn = _button(name)
            btn.clicked.connect(
                lambda _checked=False, q=name.lower(): self._quality(q))
            self._quality_buttons[name.lower()] = btn
            row.addWidget(btn)
        row.addStretch(1)
        box.addLayout(row)

        row = QHBoxLayout()
        self._labels_btn = _button("LABELS")
        self._labels_btn.clicked.connect(self._labels_toggled)
        row.addWidget(self._labels_btn)
        self._play_btn = _button("PAUSE")
        self._play_btn.clicked.connect(self._play_toggled)
        row.addWidget(self._play_btn)
        reset = _button("RESET")
        reset.clicked.connect(self._reset)
        row.addWidget(reset)
        box.addLayout(row)

    @staticmethod
    def _caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(mono_font(8))
        label.setStyleSheet(f"color: {C.TEXT_MED};")
        label.setFixedWidth(46)
        return label

    @staticmethod
    def _readout(text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(mono_font(8, QFont.Weight.Bold))
        label.setStyleSheet(f"color: {C.ACC2};")
        label.setFixedWidth(38)
        label.setAlignment(Qt.AlignmentFlag.AlignRight)
        return label

    @staticmethod
    def _slider(low: int, high: int) -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ background: {C.BAR_BG}; "
            f"height: 4px; }} "
            f"QSlider::handle:horizontal {{ background: {C.PRI}; "
            f"width: 10px; margin: -5px 0; border-radius: 5px; }}"
        )
        return slider

    def _send(self, name: str, args: dict) -> None:
        if self._runtime is not None:
            self._runtime.command(name, args)

    def _explode_moved(self, value: int) -> None:
        self._explode_read.setText("%d%%" % value)
        if self._updating:
            return
        self._send("explode", {"factor": value / 100.0})

    def _section_toggled(self) -> None:
        self._section_on = not self._section_on
        self._cut.setText("ON" if self._section_on else "CUT")
        self._cut.setStyleSheet(
            btn_css("primary" if self._section_on else "dim"))
        self._apply_section()

    def _section_axis(self, axis: str) -> None:
        self._axis = axis
        for name, btn in self._axis_buttons.items():
            btn.setStyleSheet(btn_css("primary" if name == axis else "dim"))
        self._apply_section()

    def _section_moved(self, value: int) -> None:
        self._cut_read.setText("%.2f" % (value / 100.0))
        if self._updating or not self._section_on:
            return
        self._apply_section()

    def _apply_section(self) -> None:
        self._send("section", {"on": self._section_on, "axis": self._axis,
                               "position": self._cutpos.value() / 100.0})

    def _quality(self, preset: str) -> None:
        self._send("quality", {"preset": preset})

    def _labels_toggled(self) -> None:
        self._labels_on = not self._labels_on
        self._labels_btn.setText("ON" if self._labels_on else "LABELS")
        self._labels_btn.setStyleSheet(
            btn_css("primary" if self._labels_on else "dim"))
        self._send("setLabels", {"visible": self._labels_on})

    def _play_toggled(self) -> None:
        self._paused = not self._paused
        self._play_btn.setText("PLAY" if self._paused else "PAUSE")
        self._play_btn.setStyleSheet(
            btn_css("primary" if self._paused else "dim"))
        self._send("pause" if self._paused else "play", {})

    def _reset(self) -> None:
        self._send("reset", {})

    def _sync_view(self, state) -> None:
        """Read the controls back from the scene, so they never lie."""
        if self._updating:
            return
        self._updating = True
        try:
            try:
                explode = int(round(float(state.explode or 0) * 100))
            except (TypeError, ValueError):
                explode = 0
            if self._explode.value() != explode:
                self._explode.setValue(explode)
            self._explode_read.setText("%d%%" % explode)

            section = state.section if isinstance(state.section, dict) else {}
            axis = str(section.get("axis") or self._axis)
            self._axis = axis
            for name, btn in self._axis_buttons.items():
                btn.setStyleSheet(btn_css("primary" if name == axis else "dim"))
            enabled = bool(section.get("enabled"))
            if enabled != self._section_on:
                self._section_on = enabled
                self._cut.setText("ON" if enabled else "CUT")
                self._cut.setStyleSheet(
                    btn_css("primary" if enabled else "dim"))

            quality = str(state.quality or "").lower()
            for name, btn in self._quality_buttons.items():
                btn.setStyleSheet(
                    btn_css("primary" if name == quality else "dim"))
        finally:
            self._updating = False

    def _refresh_metrics(self, state) -> None:
        metrics = state.metrics if isinstance(state.metrics, dict) else {}
        bits = []
        try:
            bits.append("%d fps" % round(float(metrics.get("fps") or 0)))
        except (TypeError, ValueError):
            pass
        if metrics.get("drawCalls"):
            bits.append("%d calls" % int(metrics["drawCalls"]))
        if metrics.get("triangles"):
            bits.append("%d tris" % int(metrics["triangles"]))
        if state.quality:
            bits.append(str(state.quality))
        self._metrics.setText("  ".join(bits))

    def _refresh_params(self, state) -> None:
        params = state.params if isinstance(state.params, dict) else {}
        signature = "p:" + "|".join(sorted(params.keys()))
        if signature != getattr(self, "_param_shape", ""):
            self._param_shape = signature
            self._clear(self._params_box)
            self._sliders = {}
            for name in sorted(params.keys()):
                try:
                    value = float(params[name])
                except (TypeError, ValueError):
                    continue
                lo, hi = self._range_for(value)
                row = QVBoxLayout()
                head = QHBoxLayout()
                label = QLabel(str(name)[:20])
                label.setFont(mono_font(8))
                label.setStyleSheet(f"color: {C.TEXT_MED};")
                head.addWidget(label, 1)
                read = QLabel(self._show(value))
                read.setFont(mono_font(8, QFont.Weight.Bold))
                read.setStyleSheet(f"color: {C.ACC2};")
                read.setAlignment(Qt.AlignmentFlag.AlignRight)
                head.addWidget(read)
                row.addLayout(head)
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(0, 1000)
                slider.setValue(int(round((value - lo) / (hi - lo) * 1000)))
                slider.setStyleSheet(
                    f"QSlider::groove:horizontal {{ background: {C.BAR_BG}; "
                    f"height: 4px; }} "
                    f"QSlider::handle:horizontal {{ background: {C.PRI}; "
                    f"width: 10px; margin: -5px 0; border-radius: 5px; }}"
                )
                slider.valueChanged.connect(
                    lambda v, n=name, r=(lo, hi), d=read:
                    self._slider_moved(n, r, v, d))
                row.addWidget(slider)
                self._params_box.addLayout(row)
                self._sliders[name] = (slider, read, lo, hi)

    @staticmethod
    def _range_for(value: float) -> tuple:
        if 0.0 <= value <= 1.0:
            return (0.0, 1.0)
        if value <= 0.0:
            return (value * 2.0, 0.0)
        return (0.0, value * 2.0)

    @staticmethod
    def _show(value: float) -> str:
        try:
            return "%g" % float(value)
        except (TypeError, ValueError):
            return str(value)

    def _slider_moved(self, name, span, position, read) -> None:
        lo, hi = span
        value = lo + (hi - lo) * (float(position) / 1000.0)
        read.setText(self._show(value))
        if self._runtime is not None:
            self._runtime.command("setParam", {"name": name, "value": value})

    def _refresh_scene(self, state) -> None:
        """The parts, as a tree: what is under what, and what is hidden.

        Clicking a part isolates it. The tree comes from the scene's own
        hierarchy, so it shows the assembly the way it is really built.
        """
        tree = [node for node in (state.hierarchy or [])
                if isinstance(node, dict)]
        scene = {}
        for item in (state.scene or []):
            if isinstance(item, dict) and item.get("id"):
                scene[str(item["id"])] = item
        signature = self._tree_signature(tree, scene)
        if signature == getattr(self, "_scene_shape", ""):
            return
        self._scene_shape = signature
        self._clear(self._scene_box)
        if tree:
            self._fill_tree(self._scene_box, tree, scene, 0)
        else:
            for ident in sorted(scene):
                self._add_tree_row(self._scene_box, scene[ident], scene, 0)

    @staticmethod
    def _tree_signature(tree, scene) -> str:
        parts = []

        def walk(nodes):
            for node in nodes:
                ident = str(node.get("id") or "")
                item = scene.get(ident) or node
                parts.append("%s:%s:%s" % (ident, item.get("visible", True),
                                           item.get("opacity", 1.0)))
                walk(node.get("children") or [])

        walk(tree)
        if not parts:
            for ident in sorted(scene):
                item = scene[ident]
                parts.append("%s:%s:%s" % (ident, item.get("visible", True),
                                           item.get("opacity", 1.0)))
        return "|".join(parts)

    def _fill_tree(self, layout, nodes, scene, depth: int) -> None:
        for node in nodes:
            ident = str(node.get("id") or "")
            if not ident:
                continue
            item = scene.get(ident) or node
            self._add_tree_row(layout, item, scene, depth)
            self._fill_tree(layout, node.get("children") or [], scene,
                            depth + 1)

    def _add_tree_row(self, layout, item, scene, depth: int) -> None:
        ident = str(item.get("id") or "")
        if not ident:
            return
        visible = item.get("visible", True)
        try:
            alpha = float(item.get("opacity", 1.0))
        except (TypeError, ValueError):
            alpha = 1.0
        text = str(item.get("name") or ident)[:18]
        if not visible:
            text += "  (hidden)"
        elif alpha < 0.999:
            text += "  %d%%" % round(alpha * 100)
        row = QHBoxLayout()
        if depth:
            row.addSpacing(min(depth, 6) * 9)
        btn = _button(text)
        btn.setStyleSheet(btn_css("primary" if visible else "dim"))
        btn.clicked.connect(
            lambda _checked=False, i=ident: self._isolate(i))
        row.addWidget(btn, 1)
        layout.addLayout(row)

    def _isolate(self, ident: str) -> None:
        if self._runtime is not None:
            self._runtime.command("isolate", {"id": ident})


class VisualizationStage(QWidget):
    """The central workspace: the picture, and the instruments beside it.

    This is the shape an instrument panel has - a large display with a
    narrow column of readouts down the side. The telemetry column is the
    peripheral half of the workbench: the live numbers, the sliders and
    the objects in the scene, each one clickable.
    """

    def __init__(self, runtime=None, parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"background: {C.BG};")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        self.surface = VisualizationSurface(runtime, parent=self)
        self.telemetry = VisualizationTelemetryPanel(runtime, parent=self)
        self.telemetry.setFixedWidth(272)
        layout.addWidget(self.surface, 1)
        layout.addWidget(self.telemetry, 0)

    def set_runtime(self, runtime) -> None:
        self.surface.set_runtime(runtime)
        self.telemetry.set_runtime(runtime)
