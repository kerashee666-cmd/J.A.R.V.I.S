"""Small, explicit controls for local owner-presence monitoring."""
from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QSpinBox, QTextEdit, QTimeEdit, QVBoxLayout,
)

from gui.style import hud_font
from gui.theme import C


class PresencePanel(QDialog):
    action_requested = pyqtSignal(object)

    def __init__(self, parent=None, settings: dict | None = None):
        super().__init__(parent)
        settings = settings if isinstance(settings, dict) else {}
        self.setWindowTitle("LOCAL PRESENCE")
        self.setMinimumWidth(480)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setStyleSheet(
            f"QDialog {{ background: {C.DARK}; color: {C.TEXT}; }}"
            f"QLabel {{ color: {C.TEXT}; }}"
            f"QCheckBox {{ color: {C.TEXT}; spacing: 8px; }}"
            f"QComboBox {{ color: {C.TEXT}; background: {C.PANEL2}; "
            f"border: 1px solid {C.BORDER}; padding: 4px 8px; }}"
            f"QPushButton {{ color: {C.TEXT}; background: {C.PANEL2}; "
            f"border: 1px solid {C.BORDER}; padding: 7px 10px; }}"
            f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("JARVIS-OWNED LOCAL PRESENCE")
        title.setFont(hud_font(10, QFont.Weight.Bold))
        layout.addWidget(title)

        self._status = QLabel("Presence status not received")
        self._status.setWordWrap(True)
        self._status.setStyleSheet(f"color: {C.TEXT_MED};")
        layout.addWidget(self._status)

        self._cap_label = QLabel("Cameras: probing capabilities...")
        self._cap_label.setWordWrap(True)
        self._cap_label.setStyleSheet(f"color: {C.TEXT_MED};")
        layout.addWidget(self._cap_label)

        self._recog_label = QLabel("Recognition: not enrolled")
        self._recog_label.setWordWrap(True)
        self._recog_label.setStyleSheet(f"color: {C.TEXT_MED};")
        layout.addWidget(self._recog_label)

        self._greeting_label = QLabel("Greetings: no recent greeting recorded")
        self._greeting_label.setWordWrap(True)
        self._greeting_label.setStyleSheet(f"color: {C.TEXT_MED};")
        layout.addWidget(self._greeting_label)

        self._monitor = QCheckBox("Enable local camera monitoring")
        self._monitor.setChecked(bool(settings.get("monitor_enabled", False)))
        self._monitor.toggled.connect(self._settings_changed)
        layout.addWidget(self._monitor)

        self._greetings = QCheckBox("Allow context-aware return greetings")
        self._greetings.setChecked(bool(settings.get("greetings_enabled", True)))
        self._greetings.toggled.connect(self._settings_changed)
        layout.addWidget(self._greetings)

        ir_row = QHBoxLayout()
        ir_title = QLabel("IR burst mode:")
        ir_title.setStyleSheet(f"color: {C.TEXT_MED};")
        ir_row.addWidget(ir_title)
        self._ir_mode = QComboBox()
        self._ir_mode.addItem("On-Demand (Recommended)", "on_demand")
        self._ir_mode.addItem("Low-Light Only", "low_light_only")
        self._ir_mode.addItem("Disabled", "disabled")
        self._set_ir_combo(settings.get("ir_mode", "on_demand"))
        self._ir_mode.currentIndexChanged.connect(self._settings_changed)
        ir_row.addWidget(self._ir_mode, 1)
        layout.addLayout(ir_row)

        timing = QHBoxLayout()
        self._cooldown = QSpinBox()
        self._cooldown.setRange(0, 1440)
        self._cooldown.setSuffix(" min cooldown")
        self._cooldown.setValue(
            max(0, min(1440, int(settings.get("greeting_cooldown_seconds", 1200) // 60)))
        )
        self._cooldown.valueChanged.connect(self._settings_changed)
        timing.addWidget(self._cooldown)
        self._absence = QSpinBox()
        self._absence.setRange(0, 1440)
        self._absence.setSuffix(" min away")
        self._absence.setValue(
            max(0, min(1440, int(settings.get(
                "min_absence_for_greeting_seconds", 300,
            ) // 60)))
        )
        self._absence.valueChanged.connect(self._settings_changed)
        timing.addWidget(self._absence)
        self._grace = QSpinBox()
        self._grace.setRange(0, 600)
        self._grace.setSuffix(" s grace")
        self._grace.setValue(
            max(0, min(600, int(settings.get("absence_grace_seconds", 60))))
        )
        self._grace.valueChanged.connect(self._settings_changed)
        timing.addWidget(self._grace)
        layout.addLayout(timing)

        quiet_row = QHBoxLayout()
        self._quiet_hours = QCheckBox("Quiet hours")
        quiet = settings.get("quiet_hours")
        quiet = quiet if isinstance(quiet, dict) else {}
        self._quiet_hours.setChecked(quiet.get("enabled") is True)
        self._quiet_hours.toggled.connect(self._settings_changed)
        quiet_row.addWidget(self._quiet_hours)
        self._quiet_start = QTimeEdit()
        self._quiet_start.setDisplayFormat("HH:mm")
        self._quiet_start.setTime(self._parse_time(quiet.get("start"), "22:00"))
        self._quiet_end = QTimeEdit()
        self._quiet_end.setDisplayFormat("HH:mm")
        self._quiet_end.setTime(self._parse_time(quiet.get("end"), "08:00"))
        self._quiet_start.setEnabled(self._quiet_hours.isChecked())
        self._quiet_end.setEnabled(self._quiet_hours.isChecked())
        self._quiet_start.timeChanged.connect(self._settings_changed)
        self._quiet_end.timeChanged.connect(self._settings_changed)
        quiet_row.addWidget(self._quiet_start)
        quiet_row.addWidget(self._quiet_end)
        layout.addLayout(quiet_row)

        self._detail = QTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setMaximumHeight(120)
        self._detail.setPlaceholderText(
            "Camera diagnostics and enrollment status appear here."
        )
        self._detail.setStyleSheet(
            f"QTextEdit {{ background: {C.PANEL}; color: {C.TEXT_MED}; "
            f"border: 1px solid {C.BORDER}; }}"
        )
        layout.addWidget(self._detail)

        actions = QHBoxLayout()
        self._enroll = QPushButton("ENROLL OWNER")
        self._enroll.clicked.connect(self._confirm_enrollment)
        actions.addWidget(self._enroll)
        self._diagnose = QPushButton("RUN DIAGNOSTICS")
        self._diagnose.clicked.connect(
            lambda: self.action_requested.emit({"action": "diagnose"})
        )
        actions.addWidget(self._diagnose)
        self._remove = QPushButton("REMOVE ENROLLMENT")
        self._remove.clicked.connect(self._confirm_removal)
        actions.addWidget(self._remove)
        layout.addLayout(actions)

        privacy = QLabel(
            "Frames are processed locally and never recorded or sent to Gemini. "
            "Windows authentication is not changed."
        )
        privacy.setWordWrap(True)
        privacy.setStyleSheet(f"color: {C.TEXT_DIM};")
        layout.addWidget(privacy)

    def _set_ir_combo(self, mode: object) -> None:
        target = mode if isinstance(mode, str) else "on_demand"
        idx = self._ir_mode.findData(target)
        self._ir_mode.setCurrentIndex(idx if idx >= 0 else 0)

    def _settings_changed(self, _value: object = None) -> None:
        self._quiet_start.setEnabled(self._quiet_hours.isChecked())
        self._quiet_end.setEnabled(self._quiet_hours.isChecked())
        self.action_requested.emit({
            "action": "settings",
            "monitor_enabled": self._monitor.isChecked(),
            "greetings_enabled": self._greetings.isChecked(),
            "ir_mode": self._ir_mode.currentData() or "on_demand",
            "greeting_cooldown_seconds": self._cooldown.value() * 60,
            "min_absence_for_greeting_seconds": self._absence.value() * 60,
            "absence_grace_seconds": self._grace.value(),
            "quiet_hours_enabled": self._quiet_hours.isChecked(),
            "quiet_hours_start": self._quiet_start.time().toString("HH:mm"),
            "quiet_hours_end": self._quiet_end.time().toString("HH:mm"),
        })

    def _confirm_enrollment(self) -> None:
        answer = QMessageBox.question(
            self,
            "Enroll owner locally?",
            "JARVIS will capture several face samples in memory and save only "
            "encrypted face templates to this Windows user profile. No video "
            "or camera frames will be saved. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.action_requested.emit({"action": "enroll"})

    def _confirm_removal(self) -> None:
        answer = QMessageBox.question(
            self,
            "Remove local enrollment?",
            "Delete the encrypted owner templates and stop local monitoring?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.action_requested.emit({"action": "remove"})

    def set_status(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        active = event.get("camera_active") is True
        raw_state = str(event.get("state") or "unknown")
        state = raw_state.replace("_", " ").upper()
        busy = raw_state in {
            "enrolling", "enrollment_saved", "diagnostic", "stopping",
        }
        enrolled = event.get("enrolled") is True
        for control in (self._monitor, self._greetings, self._ir_mode,
                        self._enroll, self._diagnose):
            control.setEnabled(not busy)
        self._enroll.setText("RE-ENROLL OWNER" if enrolled else "ENROLL OWNER")
        self._remove.setEnabled((not busy) and enrolled)

        ir_active = event.get("ir_active") is True
        ir_tag = "  ·  IR BURST ACTIVE" if ir_active else ""
        self._status.setText(
            f"{'● CAMERA ACTIVE — LOCAL PROCESSING' if active else '○ CAMERA INACTIVE'}"
            f"  ·  {state}{ir_tag}\n{str(event.get('message') or '')}"
        )
        if raw_state == "camera_retracted_or_covered":
            color = C.WARN if hasattr(C, "WARN") else C.TEXT_MED
        else:
            color = C.GREEN if active else C.TEXT_MED
        self._status.setStyleSheet(f"color: {color};")

        caps = event.get("capabilities")
        if isinstance(caps, dict):
            rgb_str = (
                f"{caps.get('rgb_name') or 'RGB'} ({caps.get('rgb_backend') or 'ok'})"
                if caps.get("rgb_available") else "unavailable"
            )
            ir_str = (
                f"{caps.get('ir_name') or 'IR'} ({caps.get('ir_backend') or 'ok'})"
                if caps.get("ir_available") else "unavailable"
            )
            winrt_status = caps.get("winrt_status") or "unknown"
            self._cap_label.setText(
                f"Cameras — RGB: {rgb_str}  ·  IR: {ir_str}  ·  WinRT: {winrt_status}"
            )

        counts = event.get("template_counts")
        sim = event.get("similarity")
        if sim is None:
            sim = event.get("last_similarity")
        if "enrolled" in event or isinstance(counts, dict) or sim is not None:
            if enrolled:
                if isinstance(counts, dict):
                    tpl_text = f"RGB: {counts.get('rgb', 0)}, IR: {counts.get('ir', 0)}"
                else:
                    tpl_text = "encrypted templates present"
                sim_text = (
                    f"{float(sim):.3f}"
                    if isinstance(sim, (int, float)) else "waiting for match"
                )
                self._recog_label.setText(
                    f"Recognition — Enrolled ({tpl_text})  ·  Last similarity: {sim_text}"
                )
            else:
                self._recog_label.setText("Recognition — Not enrolled locally")

        if any(
            key in event
            for key in ("greeting_status", "last_greeting_text", "last_greeting_at", "last_greeting_reason")
        ):
            g_status = str(event.get("greeting_status") or ("Ready" if self._greetings.isChecked() else "Disabled"))
            g_text = str(event.get("last_greeting_text") or "").strip()
            g_at = event.get("last_greeting_at")
            g_reason = str(event.get("last_greeting_reason") or "").strip()
            if g_text:
                when = ""
                if isinstance(g_at, (int, float)) and g_at > 0:
                    when = datetime.fromtimestamp(g_at).strftime("%H:%M")
                meta = ", ".join(item for item in (when, g_reason) if item)
                suffix = f" ({meta})" if meta else ""
                self._greeting_label.setText(f'Greetings ({g_status}) — "{g_text}"{suffix}')
            else:
                self._greeting_label.setText(f"Greetings — {g_status}")

        diagnostic = event.get("diagnostic")
        if isinstance(diagnostic, dict):
            lines = []
            for label in ("rgb", "ir"):
                details = diagnostic.get(label)
                if isinstance(details, dict):
                    fmt = f", {details['pixel_format']}" if details.get("pixel_format") else ""
                    luma_str = (
                        f", luma {details['luma']:.1f}, std {details['std']:.1f}"
                        if "luma" in details else ""
                    )
                    lines.append(
                        f"{label.upper()}: {details['name']} [{details.get('backend', 'opencv')}] — "
                        f"{details['width']}×{details['height']}, "
                        f"{details['fps']:.1f} fps{fmt}{luma_str}"
                    )
                else:
                    lines.append(f"{label.upper()}: {details}")
            lines.extend((
                f"Simultaneous RGB/IR: {diagnostic.get('simultaneous_capture')}",
                f"Windows locked: {diagnostic.get('locked_session')}",
                f"Display off: {diagnostic.get('display_off')}",
                f"Sleep: {diagnostic.get('sleep')}",
            ))
            self._detail.setPlainText("\n".join(lines))
        elif raw_state in ("enrolled", "not_enrolled", "error"):
            self._detail.setPlainText(str(event.get("message") or ""))

    def set_settings(self, settings: dict) -> None:
        if not isinstance(settings, dict):
            return
        controls = (
            self._monitor, self._greetings, self._ir_mode, self._cooldown,
            self._absence, self._grace, self._quiet_hours, self._quiet_start,
            self._quiet_end,
        )
        for control in controls:
            control.blockSignals(True)
        self._monitor.setChecked(settings.get("monitor_enabled") is True)
        self._greetings.setChecked(settings.get("greetings_enabled") is True)
        self._set_ir_combo(settings.get("ir_mode", "on_demand"))
        self._cooldown.setValue(max(0, min(
            1440, int(settings.get("greeting_cooldown_seconds", 1200) // 60),
        )))
        self._absence.setValue(max(0, min(
            1440, int(settings.get("min_absence_for_greeting_seconds", 300) // 60),
        )))
        self._grace.setValue(max(0, min(
            600, int(settings.get("absence_grace_seconds", 60)),
        )))
        quiet = settings.get("quiet_hours")
        quiet = quiet if isinstance(quiet, dict) else {}
        self._quiet_hours.setChecked(quiet.get("enabled") is True)
        self._quiet_start.setTime(self._parse_time(quiet.get("start"), "22:00"))
        self._quiet_end.setTime(self._parse_time(quiet.get("end"), "08:00"))
        self._quiet_start.setEnabled(self._quiet_hours.isChecked())
        self._quiet_end.setEnabled(self._quiet_hours.isChecked())
        for control in controls:
            control.blockSignals(False)

    @staticmethod
    def _parse_time(value, fallback: str):
        from PyQt6.QtCore import QTime
        parsed = QTime.fromString(value, "HH:mm") if isinstance(value, str) else QTime()
        return parsed if parsed.isValid() else QTime.fromString(fallback, "HH:mm")
