"""Line icons (inline SVG) and the painted tray icon."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import status as S

_P = {
    "overview": '<circle cx="12" cy="12" r="8.5"/><path d="M12 12l4-3"/><path d="M12 3.5v2M20.5 12h-2M3.5 12h2"/>',
    "activity": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    "folder": '<path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "exclude": '<path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/><path d="M9.5 11.5l5 5M14.5 11.5l-5 5"/>',
    "account": '<circle cx="12" cy="9" r="3.5"/><path d="M5 19.5c1.2-3 4-4.5 7-4.5s5.8 1.5 7 4.5"/>',
    "network": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 2.6 3.5 5.4 3.5 8.5s-1 5.9-3.5 8.5c-2.5-2.6-3.5-5.4-3.5-8.5s1-5.9 3.5-8.5z"/>',
    "bell": '<path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 1.5h-14z"/><path d="M10 20.5h4"/>',
    "appearance": '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17" /><path d="M12 7h4M12 11h6M12 15h5"/>',
    "general": '<path d="M5 7h9M18 7h1M5 12h3M12 12h7M5 17h11M19 17h0"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="17.5" cy="17" r="1.5"/>',
    "diagnostics": '<path d="M3.5 12h4l2-5 4 10 2-5h5"/>',
    "log": '<path d="M7 3.5h7l4 4v13H7z"/><path d="M14 3.5v4h4M9.5 12h6M9.5 15.5h6"/>',
    "about": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5M12 7.5v.5"/>',
    "sync": '<path d="M19 8.5A7.5 7.5 0 0 0 5.6 7.4M5 15.5a7.5 7.5 0 0 0 13.4 1.1"/><path d="M19 4.5v4h-4M5 19.5v-4h4"/>',
    "pause": '<path d="M8.5 6v12M15.5 6v12"/>',
    "play": '<path d="M8 5.5v13l10.5-6.5z"/>',
    "stop": '<rect x="6.5" y="6.5" width="11" height="11" rx="1.5"/>',
    "restart": '<path d="M5 12a7 7 0 1 0 2.1-5"/><path d="M5 4v4h4"/>',
    "external": '<path d="M13.5 4.5h6v6M19.5 4.5l-8 8"/><path d="M17.5 14v4.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1H10"/>',
    "copy": '<rect x="8.5" y="8.5" width="11" height="11" rx="1.5"/><path d="M15.5 8.5v-3a1 1 0 0 0-1-1h-9a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3"/>',
    "trash": '<path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "warn": '<path d="M12 4l9 15.5H3z"/><path d="M12 10v4.5M12 17v.3"/>',
    "fail": '<circle cx="12" cy="12" r="8.5"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5M12 7.5v.5"/>',
    "upload": '<path d="M12 15.5V4.5M7.5 9L12 4.5 16.5 9"/><path d="M4.5 15v3.5a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1V15"/>',
    "file": '<path d="M7 3.5h7l4 4v13H7z"/><path d="M14 3.5v4h4"/>',
    "quit": '<path d="M14 4.5H6a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h8"/><path d="M10.5 12h9.5M17 8.5l3.5 3.5-3.5 3.5"/>',
    "window": '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M3.5 9h17"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/>',
    "key": '<circle cx="8" cy="14" r="4"/><path d="M11 11l8.5-8.5M16 6l2.5 2.5M14 8l2 2"/>',
    "moon": '<path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z"/>',
    "cloud": '<path d="M7 18.5a4 4 0 0 1-.5-8 5.5 5.5 0 0 1 10.6-1.3A4.6 4.6 0 0 1 17 18.5z"/>',
}


@lru_cache(maxsize=512)
def _pixmap(name: str, color: str, size: int, scale: float) -> QPixmap:
    body = _P.get(name, _P["info"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    px = int(size * scale)
    img = QImage(px, px, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, px, px))
    p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(scale)
    return pm


def icon(name: str, color: str = "#8D95A3", size: int = 20) -> QIcon:
    ic = QIcon()
    for scale in (1.0, 2.0):
        ic.addPixmap(_pixmap(name, color, size, scale))
    return ic


# --------------------------------------------------------------- tray icon
STATE_COLORS = {
    S.IDLE: "#22A57A",
    S.INDEX: "#D99A1E",
    S.BUSY: "#3D7BFD",
    S.STARTING: "#3D7BFD",
    S.PAUSED: "#D99A1E",
    S.NO_NET: "#8D95A3",
    S.ERROR: "#E2474B",
    S.STOPPED: "#8D95A3",
    S.MISSING: "#E2474B",
    S.UNKNOWN: "#8D95A3",
}


def _cloud_path(r: QRectF) -> QPainterPath:
    w, h, x, y = r.width(), r.height(), r.x(), r.y()
    shapes = []
    base = QPainterPath()
    base.addRoundedRect(QRectF(x + w * 0.04, y + h * 0.46, w * 0.92, h * 0.38), h * 0.19, h * 0.19)
    shapes.append(base)
    for ex, ey, ed in ((0.12, 0.34, 0.38), (0.30, 0.14, 0.50), (0.56, 0.36, 0.34)):
        e = QPainterPath()
        e.addEllipse(QRectF(x + w * ex, y + h * ey, w * ed, h * ed))
        shapes.append(e)
    path = shapes[0]
    for e in shapes[1:]:
        path = path.united(e)
    return path


def tray_icon(state: str, style: str = "color", progress: float | None = None, frame: int = 0) -> QIcon:
    ic = QIcon()
    for size in (22, 32, 48, 64):
        ic.addPixmap(_tray_pixmap(state, style, size, None if progress is None else round(progress, 2), frame))
    return ic


@lru_cache(maxsize=256)
def _tray_pixmap(state: str, style: str, size: int, progress: float | None, frame: int) -> QPixmap:
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    body = {"mono-light": "#F2F4F7", "mono-dark": "#262B35"}.get(style, "#E9EDF3" if style == "color" else "#F2F4F7")
    dot = STATE_COLORS.get(state, "#8D95A3")
    if style != "color":
        dot = body
    cloud = _cloud_path(QRectF(0, size * 0.02, size, size * 0.96))
    if style == "color":
        p.setPen(QPen(QColor("#2A3140"), max(1.0, size / 24)))
    else:
        p.setPen(Qt.NoPen)
    p.setBrush(QColor(body))
    p.drawPath(cloud)

    # state badge, bottom-right
    br = size * 0.40
    rect = QRectF(size - br - size * 0.01, size - br - size * 0.01, br, br)
    cut = QColor(0, 0, 0, 0)
    p.setCompositionMode(QPainter.CompositionMode_Clear)
    p.setBrush(cut)
    p.drawEllipse(rect.adjusted(-size * 0.06, -size * 0.06, size * 0.06, size * 0.06))
    p.setCompositionMode(QPainter.CompositionMode_SourceOver)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(dot))
    p.drawEllipse(rect)

    glyph = QColor("#FFFFFF") if style == "color" else QColor("#262B35" if style == "mono-light" else "#F2F4F7")
    pen = QPen(glyph, max(1.2, size / 16), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    c = rect.center()
    g = br * 0.26
    if state == S.IDLE:
        path = QPainterPath(QPointF(c.x() - g, c.y()))
        path.lineTo(c.x() - g * 0.2, c.y() + g * 0.8)
        path.lineTo(c.x() + g * 1.05, c.y() - g * 0.75)
        p.drawPath(path)
    elif state in (S.BUSY, S.STARTING, S.INDEX):
        start = (frame % 8) * 45 * 16
        arc = QRectF(c.x() - g * 1.1, c.y() - g * 1.1, g * 2.2, g * 2.2)
        p.drawArc(arc, -start, 270 * 16)
    elif state in (S.ERROR, S.MISSING):
        p.drawLine(QPointF(c.x(), c.y() - g), QPointF(c.x(), c.y() + g * 0.25))
        p.drawPoint(QPointF(c.x(), c.y() + g * 0.95))
    elif state == S.PAUSED:
        p.drawLine(QPointF(c.x() - g * 0.45, c.y() - g * 0.8), QPointF(c.x() - g * 0.45, c.y() + g * 0.8))
        p.drawLine(QPointF(c.x() + g * 0.45, c.y() - g * 0.8), QPointF(c.x() + g * 0.45, c.y() + g * 0.8))
    else:  # stopped / no net / unknown
        p.drawLine(QPointF(c.x() - g * 0.9, c.y()), QPointF(c.x() + g * 0.9, c.y()))
    p.end()
    return QPixmap.fromImage(img)


def app_icon_svg() -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            '<rect x="2" y="2" width="60" height="60" rx="16" fill="#232833"/>'
            '<path d="M20 44a8 8 0 0 1-1-15.9 11 11 0 0 1 21.2-2.6A9.2 9.2 0 0 1 40 44z" fill="#E9EDF3"/>'
            '<circle cx="45" cy="44" r="8" fill="#22A57A" stroke="#232833" stroke-width="3"/>'
            '<path d="M41.5 44l2.4 2.4 4.6-4.6" stroke="#fff" stroke-width="2" fill="none" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg>')


def app_icon() -> QIcon:
    ic = QIcon()
    r = QSvgRenderer(QByteArray(app_icon_svg().encode()))
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        r.render(p, QRectF(0, 0, size, size))
        p.end()
        ic.addPixmap(QPixmap.fromImage(img))
    return ic
