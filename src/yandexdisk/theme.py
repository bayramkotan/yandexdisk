"""Light and dark palettes and the application stylesheet."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication, QPalette, QColor

DARK = {
    "bg": "#1C2028", "side": "#181B22", "surface": "#232833", "raised": "#2A303C",
    "line": "#323947", "text": "#E4E7EC", "muted": "#8D95A3", "faint": "#5E6675",
    "accent": "#5B8DFF", "accent_text": "#FFFFFF", "sel": "#2C3A5C",
    "ok": "#2FB487", "warn": "#E0A526", "err": "#EE5A5E", "input": "#1F242D",
}
LIGHT = {
    "bg": "#F3F5F8", "side": "#E9EDF2", "surface": "#FFFFFF", "raised": "#F7F8FA",
    "line": "#D8DDE5", "text": "#1A2030", "muted": "#5E6778", "faint": "#98A0AE",
    "accent": "#2F6BF0", "accent_text": "#FFFFFF", "sel": "#DCE6FD",
    "ok": "#1E9A70", "warn": "#B9800F", "err": "#D63A3F", "input": "#FFFFFF",
}


_initial_dark: bool | None = None


def system_is_dark() -> bool:
    global _initial_dark
    app = QGuiApplication.instance()
    if app is not None:
        try:
            scheme = app.styleHints().colorScheme()
            if scheme != Qt.ColorScheme.Unknown:
                return scheme == Qt.ColorScheme.Dark
        except AttributeError:
            pass
        if _initial_dark is None:
            _initial_dark = app.palette().color(QPalette.Window).lightness() < 128
        return _initial_dark
    return True


def palette_for(mode: str) -> dict:
    if mode == "light":
        return LIGHT
    if mode == "dark":
        return DARK
    return DARK if system_is_dark() else LIGHT


def apply_font(app) -> None:
    f = QFont()
    f.setFamilies(["Inter", "Cantarell", "Noto Sans", "Ubuntu", "DejaVu Sans", "sans-serif"])
    f.setPointSizeF(10)
    app.setFont(f)


def stylesheet(c: dict) -> str:
    return f"""
* {{ color: {c['text']}; }}
QMainWindow, QDialog, #Content {{ background: {c['bg']}; }}
QToolTip {{ background: {c['raised']}; color: {c['text']}; border: 1px solid {c['line']}; padding: 6px 8px; }}

#Sidebar {{ background: {c['side']}; border: none; border-right: 1px solid {c['line']}; }}
#Sidebar QListWidget {{ background: transparent; border: none; outline: 0; }}
#Sidebar QListWidget::item {{ padding: 7px 10px; margin: 1px 8px; border-radius: 6px; color: {c['muted']}; }}
#Sidebar QListWidget::item:hover {{ background: {c['surface']}; color: {c['text']}; }}
#Sidebar QListWidget::item:selected {{ background: {c['sel']}; color: {c['text']}; }}
#Brand {{ font-size: 15px; font-weight: 600; padding: 0; }}
#BrandSub {{ color: {c['muted']}; font-size: 12px; }}
#SideGroup {{ color: {c['faint']}; font-size: 11px; padding: 10px 20px 2px 20px; }}

#PageTitle {{ font-size: 22px; font-weight: 600; }}
#PageLead {{ color: {c['muted']}; font-size: 13px; }}
#SectionTitle {{ font-size: 14px; font-weight: 600; padding-top: 6px; }}
#SectionHint, #Muted {{ color: {c['muted']}; }}
#Faint {{ color: {c['faint']}; }}
#Rule {{ background: {c['line']}; max-height: 1px; min-height: 1px; border: none; }}
#Big {{ font-size: 28px; font-weight: 600; }}
#StatValue {{ font-size: 15px; font-weight: 600; }}
#StatLabel {{ color: {c['muted']}; font-size: 12px; }}
#Mono {{ font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace; }}
#Banner {{ background: {c['raised']}; border: 1px solid {c['line']}; border-radius: 8px; }}
#BannerErr {{ background: transparent; border: 1px solid {c['err']}; border-radius: 8px; }}

QPushButton {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 6px;
              padding: 6px 12px; min-height: 18px; }}
QPushButton:hover {{ border-color: {c['muted']}; }}
QPushButton:pressed {{ background: {c['raised']}; }}
QPushButton:disabled {{ color: {c['faint']}; }}
QPushButton:focus {{ border-color: {c['accent']}; }}
QPushButton#Primary {{ background: {c['accent']}; color: {c['accent_text']}; border-color: {c['accent']}; font-weight: 600; }}
QPushButton#Primary:disabled {{ background: {c['raised']}; color: {c['faint']}; border-color: {c['line']}; }}
QPushButton#Primary:hover {{ background: {c['accent']}; border-color: {c['text']}; }}
QPushButton#Danger {{ color: {c['err']}; }}
QPushButton#Flat {{ background: transparent; border: none; color: {c['accent']}; padding: 4px 6px; }}
QPushButton#Flat:hover {{ text-decoration: underline; }}
QPushButton#Flat:disabled {{ color: {c['text']}; }}
QPushButton#Tab {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 6px 12px;
                  color: {c['muted']}; }}
QPushButton#Tab:hover {{ color: {c['text']}; }}
QPushButton#Tab:checked {{ background: {c['sel']}; color: {c['text']}; font-weight: 600; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
  background: {c['input']}; border: 1px solid {c['line']}; border-radius: 6px; padding: 5px 8px;
  selection-background-color: {c['accent']}; selection-color: {c['accent_text']}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {c['accent']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['line']}; selection-background-color: {c['sel']}; }}

QCheckBox, QRadioButton {{ spacing: 8px; padding: 3px 0; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; }}
QCheckBox::indicator {{ border: 1px solid {c['muted']}; border-radius: 4px; background: {c['input']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; image: url({c['_check']}); }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {c['muted']}; border-radius: 8px; background: {c['input']}; }}
QRadioButton::indicator:checked {{ border-color: {c['accent']}; background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 {c['accent']}, stop:0.5 {c['accent']}, stop:0.56 {c['input']}, stop:1 {c['input']}); }}

QTableWidget, QTreeWidget, QListWidget {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: 8px;
  gridline-color: transparent; alternate-background-color: {c['raised']}; outline: 0; }}
QTableWidget::item, QTreeWidget::item {{ padding: 4px 6px; border: none; }}
QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {{ background: {c['sel']}; color: {c['text']}; }}
QHeaderView::section {{ background: {c['surface']}; color: {c['muted']}; border: none;
  border-bottom: 1px solid {c['line']}; padding: 6px 8px; font-weight: 500; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['line']}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {c['faint']}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {c['line']}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QProgressBar {{ background: {c['raised']}; border: none; border-radius: 3px; max-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 3px; }}

QMenuBar {{ background: {c['bg']}; border-bottom: 1px solid {c['line']}; padding: 2px 6px; }}
QMenuBar::item {{ background: transparent; padding: 5px 10px; border-radius: 5px; }}
QMenuBar::item:selected {{ background: {c['sel']}; }}
#SideSearch {{ text-align: left; color: {c['muted']}; background: {c['surface']}; padding: 7px 10px; }}
QMenu {{ background: {c['surface']}; border: 1px solid {c['line']}; padding: 6px; }}
QMenu::item {{ padding: 6px 22px 6px 10px; border-radius: 5px; }}
QMenu::item:selected {{ background: {c['sel']}; }}
QMenu::item:disabled {{ color: {c['muted']}; }}
QMenu::separator {{ height: 1px; background: {c['line']}; margin: 5px 4px; }}
"""


def _check_image(color: str) -> str:
    import os
    from pathlib import Path
    d = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "yandexdisk"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"check-{color.strip('#')}.svg"
    if not f.exists():
        f.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><path d="M4 8.2l2.6 2.6L12 5.4" '
                     f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
                     'stroke-linejoin="round"/></svg>')
    return f.as_posix()


def apply(app, mode: str) -> dict:
    c = dict(palette_for(mode))
    c["_check"] = _check_image(c["accent_text"])
    pal = app.palette()
    pal.setColor(QPalette.Window, QColor(c["bg"]))
    pal.setColor(QPalette.Base, QColor(c["surface"]))
    pal.setColor(QPalette.Text, QColor(c["text"]))
    pal.setColor(QPalette.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.Button, QColor(c["surface"]))
    pal.setColor(QPalette.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.Highlight, QColor(c["accent"]))
    pal.setColor(QPalette.HighlightedText, QColor(c["accent_text"]))
    pal.setColor(QPalette.PlaceholderText, QColor(c["faint"]))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(c))
    return c
