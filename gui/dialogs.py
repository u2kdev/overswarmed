"""
dialogs.py — модальные диалоги Graphite: подтверждения, ошибки, выбор E-STOP.

Без системных QMessageBox: плоская карточка с 1 px рамкой, радиус 12,
мягкая тень только у модального окна. Без чекбоксов и эмодзи.
"""

from __future__ import annotations

import html
from typing import Optional

from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QGraphicsDropShadowEffect,
    QWidget, QSizePolicy,
)

from gui import theme as T
from gui.widgets import make_button, Segmented

_ACTION_LABELS = {"loiter": "LOITER", "rtl": "RTL", "land": "LAND"}
_ACTION_DESC = {
    "loiter": "Дроны останавливаются и удерживают текущую позицию.",
    "rtl": "Дроны возвращаются на точку HOME и садятся.",
    "land": "Дроны садятся на месте.",
}


class _BaseDialog(QDialog):
    def __init__(self, parent, title: str, width: int = 440, accent: str = T.ACCENT):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle(title)
        self._drag_pos: Optional[QPoint] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)

        card = QFrame(self)
        card.setObjectName("DialogCard")
        card.setStyleSheet(
            f"QFrame#DialogCard {{ background: {T.BG_1}; border: 1px solid {T.BORDER_STRONG};"
            f" border-radius: 12px; }}")
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 150))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)

        self.card = card
        self.body = QVBoxLayout(card)
        self.body.setContentsMargins(20, 18, 20, 16)
        self.body.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.bar = QFrame()
        self.bar.setFixedSize(3, 18)
        self.bar.setStyleSheet(f"background: {accent}; border: none; border-radius: 1px;")
        head.addWidget(self.bar)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet(
            f"color: {T.TEXT_1}; font-size: 15px; font-weight: 600; background: transparent;")
        head.addWidget(self.title_lbl, 1)
        self.body.addLayout(head)

        self.text_lbl = QLabel("")
        self.text_lbl.setWordWrap(True)
        self.text_lbl.setTextFormat(Qt.RichText)
        self.text_lbl.setStyleSheet(
            f"color: {T.TEXT_2}; font-size: 12px; background: transparent;")
        self.text_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.body.addWidget(self.text_lbl)

        self.detail_lbl = QLabel("")
        self.detail_lbl.setWordWrap(True)
        self.detail_lbl.setTextFormat(Qt.RichText)
        self.detail_lbl.setStyleSheet(
            f"color: {T.TEXT_2}; background: {T.BG_2}; border: 1px solid {T.BORDER};"
            f" border-radius: 8px; padding: 8px 10px; font-family: '{T.FONT_MONO}'; font-size: 11px;")
        self.detail_lbl.hide()
        self.body.addWidget(self.detail_lbl)

        self.extra = QVBoxLayout()
        self.extra.setSpacing(8)
        self.body.addLayout(self.extra)

        self.footer = QHBoxLayout()
        self.footer.setSpacing(8)
        self.footer.addStretch()
        self.body.addSpacing(2)
        self.body.addLayout(self.footer)

        self.setFixedWidth(width + 48)

    def set_text(self, text: str, detail: str = ""):
        self.text_lbl.setText(text)
        if detail:
            self.detail_lbl.setText(detail)
            self.detail_lbl.show()
        else:
            self.detail_lbl.hide()
        self.adjustSize()

    # перетаскивание за карточку
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)


def _esc(s: str) -> str:
    return html.escape(str(s)).replace("\n", "<br>")


def confirm(parent, title: str, text: str, ok_text: str = "Подтвердить",
            cancel_text: str = "Отмена", danger: bool = False,
            detail: str = "") -> bool:
    """Модальное подтверждение действия. Возвращает True при согласии."""
    dlg = _BaseDialog(parent, title, accent=T.DANGER if danger else T.ACCENT)
    dlg.set_text(_esc(text), _esc(detail) if detail else "")
    cancel = make_button(cancel_text, kind="secondary")
    ok = make_button(ok_text, kind="danger" if danger else "primary",
                     icon="alert" if danger else "check")
    cancel.clicked.connect(dlg.reject)
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(cancel)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    return dlg.exec() == QDialog.Accepted


def show_error(parent, title: str, text: str, detail: str = ""):
    dlg = _BaseDialog(parent, title, accent=T.DANGER)
    dlg.set_text(_esc(text), _esc(detail) if detail else "")
    ok = make_button("Понятно", kind="primary")
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    dlg.exec()


def show_info(parent, title: str, text: str, detail: str = ""):
    dlg = _BaseDialog(parent, title, accent=T.ACCENT)
    dlg.set_text(_esc(text), _esc(detail) if detail else "")
    ok = make_button("OK", kind="primary")
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    dlg.exec()


def choose_estop(parent, default_action: str = "loiter") -> Optional[str]:
    """Диалог E-STOP: выбор действия (LOITER/RTL/LAND), затем подтверждение."""
    default_action = default_action if default_action in _ACTION_LABELS else "loiter"
    dlg = _BaseDialog(parent, "Аварийный стоп — E-STOP", width=460, accent=T.DANGER)
    dlg.set_text(
        "Будет отменён активный сценарий (миссия, поток или поведение).<br>"
        "Выберите действие для <b>всех подключённых дронов</b>:")
    seg = Segmented([("loiter", "LOITER"), ("rtl", "RTL"), ("land", "LAND")],
                    value=default_action)
    dlg.extra.addWidget(seg)
    desc = QLabel(_ACTION_DESC[default_action])
    desc.setWordWrap(True)
    desc.setStyleSheet(f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
    dlg.extra.addWidget(desc)

    def on_change(val: str):
        desc.setText(_ACTION_DESC.get(val, ""))

    seg.changed.connect(on_change)
    cancel = make_button("Отмена", kind="secondary")
    ok = make_button("Далее", kind="danger", icon="alert")
    cancel.clicked.connect(dlg.reject)
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(cancel)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    if dlg.exec() != QDialog.Accepted:
        return None
    action = seg.value()
    label = _ACTION_LABELS.get(action, action.upper())
    if not confirm(
            parent, "Подтвердите E-STOP",
            f"Отправить <b>{label}</b> всем подключённым дронам?<br>"
            "Активный сценарий будет отменён, автоматика не возобновится.",
            ok_text=f"E-STOP · {label}", danger=True):
        return None
    return action
