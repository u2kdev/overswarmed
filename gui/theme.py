"""
theme.py — дизайн-система «Graphite» (стиль лаунчера OpenCode).

Нейтральная графитовая гамма, плоские поверхности, тонкие 1px рамки,
один сдержанный синий акцент, плотная вёрстка. Без пастели, градиентов,
эмодзи и чекбоксов.

Шрифты: Inter (UI) и JetBrains Mono (числа/код) из gui/assets/fonts
(лицензия OFL); если файлов нет — системные Segoe UI / Cascadia Mono.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication

# ---------- палитра Graphite ----------

BG_0 = "#111113"            # фон окна
BG_1 = "#161618"            # панели, топ-бар
BG_2 = "#1C1C1F"            # карточки, поля
BG_3 = "#232326"            # поверхности / hover
BG_4 = "#2A2A2D"            # нажатие / активная строка

SURFACE = BG_3
SURFACE_HOVER = "#28282B"
SURFACE_ACTIVE = "#2F2F33"

BORDER = "#2B2B2E"
BORDER_SOFT = "rgba(255,255,255,0.06)"
BORDER_STRONG = "#3D3D41"

TEXT_1 = "#F4F4F6"          # основной текст
TEXT_2 = "#C4C4C6"          # вторичный
TEXT_3 = "#8A8A8D"          # подписи, подсказки
TEXT_4 = "#626264"          # отключённое

ACCENT = "#369EFF"          # ссылки, фокус, маршрут, активная точка
ACCENT_HOVER = "#5CB0FF"
ACCENT_2 = "#4A8DFF"
ACCENT_CYAN = "#20B8CD"     # HOME, локация
ACCENT_DIM = "#2B6FA8"

OK = "#49C970"              # armed / успех / онлайн
WARN = "#E7AF36"            # disarm / предупреждение
DANGER = "#E5484D"          # ошибка / E-STOP / RTL
INFO = "#369EFF"
PURPLE = "#8B5CF6"          # зависание / поведение
CYAN = "#20B8CD"
PINK = "#E34BA9"
ORANGE = "#FF7A45"

PRIMARY_BG = "#F4F4F6"
PRIMARY_FG = "#161618"

# совместимость со старыми именами
GLASS_TINT = BG_1
BORDER_GLASS = BORDER
RADIUS_PANEL = 10
RADIUS_CARD = 8
RADIUS_CONTROL = 6

# ---------- шрифты ----------

FONT_UI = "Inter"
FONT_DISPLAY = "Inter Display"
FONT_MONO = "JetBrains Mono"

_FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
_FONTS_LOADED = False
FONTS_OK = {"ui": False, "mono": False}


def qcolor(hex_or_rgba: str, alpha: float | None = None) -> QColor:
    """QColor из '#RRGGBB' / 'rgba(...)' с опциональной прозрачностью."""
    c = QColor(hex_or_rgba)
    if alpha is not None:
        c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def rgba(hex_color: str, alpha: float) -> str:
    """Строка rgba(...) для QSS из '#RRGGBB'."""
    c = QColor(hex_color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha:.3f})"


def load_fonts() -> dict:
    """Подключает Inter / JetBrains Mono из gui/assets/fonts (один раз)."""
    global _FONTS_LOADED, FONT_UI, FONT_DISPLAY, FONT_MONO
    if _FONTS_LOADED:
        return FONTS_OK
    _FONTS_LOADED = True
    loaded: list[str] = []
    if _FONTS_DIR.is_dir():
        for f in sorted(_FONTS_DIR.glob("*.ttf")):
            fid = QFontDatabase.addApplicationFont(str(f))
            if fid >= 0:
                loaded.extend(QFontDatabase.applicationFontFamilies(fid))
    fams = set(QFontDatabase.families())
    ui = None
    for cand in ("Inter", "Inter Variable", "Segoe UI Variable Text", "Segoe UI", "Arial"):
        if cand in fams:
            ui = cand
            break
    disp = "Inter Display" if "Inter Display" in fams else None
    for cand in ("Inter Display", "Inter", "Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI"):
        if cand in fams:
            disp = cand
            break
    mono = None
    for cand in ("JetBrains Mono", "Cascadia Mono", "Cascadia Code", "Consolas", "Courier New"):
        if cand in fams:
            mono = cand
            break
    FONT_UI = ui or "Segoe UI"
    FONT_DISPLAY = disp or FONT_UI
    FONT_MONO = mono or "Consolas"
    FONTS_OK["ui"] = "Inter" in loaded or FONT_UI.startswith("Inter")
    FONTS_OK["mono"] = "JetBrains Mono" in loaded or FONT_MONO.startswith("JetBrains")
    return FONTS_OK


def qapp_fonts(app: QApplication):
    """Загружает шрифты и задаёт базовый шрифт приложения."""
    load_fonts()
    f = QFont(FONT_UI)
    f.setPixelSize(12)
    f.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(f)
    return FONTS_OK


def _font(family: str, size: int, weight: int, spacing: float = 0.0) -> QFont:
    f = QFont(family)
    f.setPixelSize(max(6, int(size)))
    f.setWeight(QFont.Weight(int(weight)))
    f.setHintingPreference(QFont.PreferNoHinting)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def ui_font(size: int = 12, weight: int = 400) -> QFont:
    return _font(FONT_UI, size, weight)


def display_font(size: int = 16, weight: int = 600) -> QFont:
    return _font(FONT_DISPLAY, size, weight)


def mono_font(size: int = 11, weight: int = 500) -> QFont:
    return _font(FONT_MONO, size, weight)


# ---------- QSS ----------

def stylesheet() -> str:
    """Полный QSS темы Graphite (вызывать после QApplication)."""
    a, ok, warn, danger, purple, cyan = ACCENT, OK, WARN, DANGER, PURPLE, CYAN
    t1, t2, t3, t4 = TEXT_1, TEXT_2, TEXT_3, TEXT_4
    return f"""
* {{
    outline: none;
    font-family: '{FONT_UI}';
    font-size: 12px;
    color: {t1};
}}
QMainWindow, QDialog {{
    background: {BG_0};
}}
QWidget#Root, QWidget#Page, QWidget#Transparent {{
    background: transparent;
}}
QLabel {{
    background: transparent;
}}
QToolTip {{
    background: {BG_2};
    color: {t1};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 4px 7px;
    font-size: 11px;
}}

/* ---------- кнопки ---------- */
QPushButton {{
    background: {BG_3};
    color: {t1};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 5px 11px;
    font-size: 12px;
    font-weight: 500;
    min-height: 18px;
}}
QPushButton:hover {{
    background: {BG_4};
    border-color: #4A4A4F;
}}
QPushButton:pressed {{
    background: #1F1F22;
}}
QPushButton:disabled {{
    background: {BG_2};
    color: {t4};
    border-color: {BORDER};
}}
QPushButton#Primary {{
    background: {PRIMARY_BG};
    color: {PRIMARY_FG};
    border: 1px solid {PRIMARY_BG};
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: #FFFFFF;
    border-color: #FFFFFF;
}}
QPushButton#Primary:pressed {{
    background: #D9D9DE;
    border-color: #D9D9DE;
}}
QPushButton#Primary:disabled {{
    background: {BG_3};
    color: {t4};
    border-color: {BORDER};
}}
QPushButton#Success {{
    background: rgba(73,201,112,0.14);
    color: {ok};
    border: 1px solid rgba(73,201,112,0.42);
    font-weight: 600;
}}
QPushButton#Success:hover {{
    background: rgba(73,201,112,0.22);
}}
QPushButton#Danger {{
    background: {danger};
    color: #FFFFFF;
    border: 1px solid {danger};
    font-weight: 600;
}}
QPushButton#Danger:hover {{
    background: #F05A5F;
    border-color: #F05A5F;
}}
QPushButton#Danger:pressed {{
    background: #C93A3F;
}}
QPushButton#Danger:disabled {{
    background: {BG_3};
    color: {t4};
    border-color: {BORDER};
}}
QPushButton#DangerGhost {{
    background: transparent;
    color: #FF6B6F;
    border: 1px solid rgba(229,72,77,0.35);
}}
QPushButton#DangerGhost:hover {{
    background: rgba(229,72,77,0.16);
    border-color: rgba(229,72,77,0.7);
}}
QPushButton#Warn {{
    background: rgba(231,175,54,0.14);
    color: {warn};
    border: 1px solid rgba(231,175,54,0.40);
    font-weight: 600;
}}
QPushButton#Warn:hover {{
    background: rgba(231,175,54,0.22);
}}
QPushButton#Ghost {{
    background: transparent;
    border: 1px solid transparent;
    color: {t2};
}}
QPushButton#Ghost:hover {{
    background: {BG_3};
    color: {t1};
}}
QPushButton#Small {{
    padding: 3px 9px;
    font-size: 11px;
    border-radius: 6px;
}}
QPushButton#IconBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0px;
}}
QPushButton#IconBtn:hover {{
    background: {BG_3};
    border-color: {BORDER_STRONG};
}}
QPushButton#IconBtn:pressed {{
    background: {BG_4};
}}
QPushButton#Estop {{
    background: transparent;
    color: #FF6B6F;
    border: 1px solid rgba(229,72,77,0.55);
    border-radius: 6px;
    padding: 4px 11px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.8px;
}}
QPushButton#Estop:hover {{
    background: rgba(229,72,77,0.16);
    border-color: rgba(229,72,77,0.95);
}}
QPushButton#Secondary {{
    background: {BG_3};
    color: {t1};
    border: 1px solid {BORDER_STRONG};
}}
QPushButton#SegBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 4px 10px;
    color: {t3};
    font-size: 11px;
    font-weight: 500;
    min-height: 16px;
}}
QPushButton#SegBtn:hover {{
    color: {t1};
    background: rgba(255,255,255,0.04);
}}
QPushButton#SegBtn:checked {{
    background: {PRIMARY_BG};
    color: {PRIMARY_FG};
    border-color: {PRIMARY_BG};
    font-weight: 600;
}}
QPushButton#TabBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 5px 12px;
    color: {t3};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#TabBtn:hover {{
    color: {t1};
    background: rgba(255,255,255,0.04);
}}
QPushButton#TabBtn:checked {{
    background: {PRIMARY_BG};
    color: {PRIMARY_FG};
    border-color: {PRIMARY_BG};
    font-weight: 600;
}}
QPushButton#Chip {{
    background: {BG_2};
    color: {t2};
    border: 1px solid #2F2F33;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 500;
    min-height: 14px;
}}
QPushButton#Chip:hover {{
    border-color: {BORDER_STRONG};
    color: {t1};
}}
QPushButton#Chip:checked {{
    background: {PRIMARY_BG};
    color: {PRIMARY_FG};
    border-color: {PRIMARY_BG};
    font-weight: 600;
}}
QPushButton#ChipAccent {{
    background: {BG_2};
    color: {t2};
    border: 1px solid #2F2F33;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 500;
    min-height: 14px;
}}
QPushButton#ChipAccent:hover {{
    border-color: {ACCENT};
    color: {t1};
}}
QPushButton#ChipAccent:checked {{
    background: rgba(54,158,255,0.18);
    color: {ACCENT_HOVER};
    border-color: rgba(54,158,255,0.75);
    font-weight: 600;
}}

/* ---------- контейнеры ---------- */
QFrame#Segmented {{
    background: {BG_2};
    border: 1px solid #2A2A2D;
    border-radius: 8px;
}}
QFrame#Pill {{
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 11px;
}}
QLabel#PillText {{
    color: {t2};
    font-size: 11px;
    font-weight: 500;
}}
QFrame#TopBar {{
    background: {BG_1};
    border-bottom: 1px solid {BORDER};
}}
QFrame#Panel {{
    background: {BG_1};
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QFrame#Card {{
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 8px;
}}
QFrame#HLine {{
    background: {BORDER};
    border: none;
}}

/* ---------- типографика ---------- */
QLabel#SectionLabel {{
    color: {t3};
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.9px;
}}
QLabel#SectionHint {{
    color: {t3};
    font-size: 11px;
}}
QLabel#FieldLabel {{
    color: {t3};
    font-size: 11px;
    font-weight: 500;
}}
QLabel#PageTitle {{
    color: {t1};
    font-size: 16px;
    font-weight: 600;
}}
QLabel#PageSubtitle {{
    color: {t3};
    font-size: 11px;
}}
QLabel#CardTitle {{
    color: {t1};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#Muted {{
    color: {t3};
    font-size: 11px;
}}
QLabel#AppTitle {{
    color: {t1};
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 1.6px;
}}
QLabel#AppSubtitle {{
    color: {t3};
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 1.3px;
}}
QLabel#ClockLabel {{
    color: {t2};
    font-family: '{FONT_MONO}';
    font-size: 11px;
    font-weight: 500;
}}
QLabel#HintChip {{
    color: {t3};
    background: {BG_2};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 3px 8px;
    font-size: 10px;
}}
QLabel#ErrorText {{
    color: {danger};
    font-size: 11px;
}}
QLabel#LogText {{
    color: {t2};
    font-size: 11px;
}}

/* ---------- поля ввода ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: #18181B;
    color: {t1};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
    min-height: 20px;
    selection-background-color: #27578A;
    selection-color: {t1};
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
    border-color: {BORDER_STRONG};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {ACCENT};
}}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    color: {t4};
    background: {BG_1};
}}
QLineEdit::placeholder {{
    color: {t4};
}}
QComboBox {{
    padding-right: 22px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    width: 0px;
    height: 0px;
}}
QComboBox QAbstractItemView {{
    background: {BG_2};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 4px;
    outline: 0;
    selection-background-color: {BG_4};
    selection-color: {t1};
}}
QComboBox QAbstractItemView::item {{
    padding: 5px 8px;
    border-radius: 4px;
    min-height: 20px;
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    width: 15px;
    border: none;
    background: transparent;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    width: 7px;
    height: 7px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    width: 7px;
    height: 7px;
}}
QTextEdit, QPlainTextEdit {{
    background: #141416;
    color: {t2};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 6px;
    font-family: '{FONT_MONO}';
    font-size: 11px;
    selection-background-color: #27578A;
}}
QTextEdit:focus, QPlainTextEdit:focus {{
    border-color: {BORDER_STRONG};
}}

/* ---------- прокрутка ---------- */
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px 0px 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: #303034;
    min-height: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: #4A4A4F;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
    background: none;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
}}
QScrollBar::handle:horizontal {{
    background: #303034;
    min-width: 28px;
    border-radius: 3px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
    background: none;
}}
QAbstractScrollArea::corner {{
    background: transparent;
}}

/* ---------- таблицы ---------- */
QTableWidget, QTableView {{
    background: {BG_1};
    alternate-background-color: #18181B;
    color: {t1};
    border: 1px solid {BORDER};
    border-radius: 8px;
    gridline-color: #222225;
    selection-background-color: rgba(54,158,255,0.18);
    selection-color: {t1};
    font-size: 11px;
}}
QTableWidget::item, QTableView::item {{
    padding: 4px 7px;
    border: none;
}}
QHeaderView::section {{
    background: {BG_2};
    color: {t3};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 6px 8px;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.4px;
}}
QTableCornerButton::section {{
    background: {BG_2};
    border: none;
    border-bottom: 1px solid {BORDER};
}}

/* ---------- прочее ---------- */
QProgressBar {{
    background: {BG_3};
    border: none;
    border-radius: 2px;
    max-height: 4px;
    min-height: 4px;
}}
QProgressBar::chunk {{
    background: {a};
    border-radius: 2px;
}}
QMenuBar {{
    background: {BG_1};
    border-bottom: 1px solid {BORDER};
    padding: 2px 8px;
    min-height: 24px;
    font-size: 12px;
}}
QMenuBar::item {{
    background: transparent;
    color: {t2};
    padding: 4px 10px;
    border-radius: 5px;
    font-size: 12px;
    font-weight: 500;
}}
QMenuBar::item:selected {{
    background: {BG_3};
    color: {t1};
}}
QMenuBar::item:pressed {{
    background: {BG_4};
    color: {t1};
}}
QMenu {{
    background: {BG_2};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 12px;
    border-radius: 5px;
    color: {t2};
}}
QMenu::item:selected {{
    background: {BG_4};
    color: {t1};
}}
QMenu::item:disabled {{
    color: {TEXT_4};
}}
QMenu::item:selected:disabled {{
    background: transparent;
    color: {TEXT_4};
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 4px 6px;
}}
QListWidget {{
    background: transparent;
    border: none;
    outline: 0;
}}
QListWidget::item {{
    border-radius: 6px;
    padding: 6px 8px;
    color: {t2};
}}
QListWidget::item:hover {{
    background: {BG_3};
}}
QListWidget::item:selected {{
    background: {BG_4};
    color: {t1};
}}
"""
