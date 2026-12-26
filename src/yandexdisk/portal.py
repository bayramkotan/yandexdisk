"""Keyboard shortcuts that work everywhere, through the desktop portal (org.freedesktop.portal.GlobalShortcuts).

The desktop asks once which keys to use and remembers the answer; the app never sees other keys.
KDE Plasma, GNOME 48+ and Hyprland offer this portal. Needs jeepney, a small pure Python D-Bus library."""
from __future__ import annotations

import threading
import uuid

from PySide6.QtCore import QObject, Signal

BUS, PATH = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.GlobalShortcuts"

SHORTCUTS = [                                    # id, what the desktop shows, keys to suggest
    ("sync", "Sync now", "CTRL+ALT+y"),
    ("toggle", "Start or stop sync", ""),
    ("window", "Open or close the control center", "CTRL+ALT+u"),
    ("folder", "Open the Yandex Disk folder", ""),
]


class Shortcuts(QObject):
    pressed = Signal(str)
    state = Signal(bool, str)                     # works, words for the settings page

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stop: threading.Event | None = None
        self._conn = None

    def start(self) -> None:
        if self._stop is None:
            self._stop = threading.Event()
            threading.Thread(target=self._run, args=(self._stop,), daemon=True).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None

    # ----------------------------------------------------------------- thread
    def _run(self, stop: threading.Event) -> None:
        try:
            from jeepney import DBusAddress, MatchRule, MessageType, message_bus, new_method_call
            from jeepney.io.blocking import open_dbus_connection
        except ImportError:
            self.state.emit(False, "This needs the Python package jeepney: pip install jeepney")
            return
        try:
            conn = open_dbus_connection(bus="SESSION")
        except (OSError, KeyError, ValueError) as e:
            self.state.emit(False, f"There is no desktop session bus: {e}")
            return
        try:
            def call(addr, method, sig=None, body=()):
                r = conn.send_and_get_reply(new_method_call(addr, method, sig, body), timeout=10)
                if r.header.message_type == MessageType.error:
                    raise RuntimeError(str(r.body[0]) if r.body else "The desktop refused")
                return r.body

            portal = DBusAddress(PATH, bus_name=BUS, interface=IFACE)
            me = conn.unique_name[1:].replace(".", "_")
            for rule in (MatchRule(type="signal", sender=BUS, interface="org.freedesktop.portal.Request"),
                         MatchRule(type="signal", sender=BUS, interface=IFACE),
                         MatchRule(type="signal", sender=BUS, interface="org.freedesktop.portal.Session")):
                conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=10)
            try:                                  # tells the desktop which app this is; newer portals only
                call(DBusAddress(PATH, bus_name=BUS, interface="org.freedesktop.host.portal.Registry"),
                     "Register", "sa{sv}", ("yandexdisk", {}))
            except (RuntimeError, TimeoutError):
                pass

            def ask(method, sig, args, options):
                """A portal answers with a signal on a path that is known before the call."""
                token = "yd" + uuid.uuid4().hex[:12]
                want = f"/org/freedesktop/portal/desktop/request/{me}/{token}"
                paths = {want}
                paths.add(call(portal, method, sig, (*args, {**options, "handle_token": ("s", token)}))[0])
                while not stop.is_set():          # the desktop may be showing its window to the person
                    m = self._next(conn, 1.0)
                    if m is None:
                        continue
                    h = m.header.fields
                    if h.get(3) == "Response" and h.get(1) in paths:
                        code, results = m.body
                        if code:
                            raise RuntimeError("The desktop did not set the shortcuts" if code != 1
                                               else "The shortcuts were not accepted")
                        return results
                return {}

            res = ask("CreateSession", "a{sv}", (), {"session_handle_token": ("s", "yd" + uuid.uuid4().hex[:12])})
            if stop.is_set():
                return
            session = res["session_handle"][1]
            wish = [(k, {"description": ("s", text), **({"preferred_trigger": ("s", keys)} if keys else {})})
                    for k, text, keys in SHORTCUTS]
            res = ask("BindShortcuts", "oa(sa{sv})sa{sv}", (session, wish, ""), {})
            if stop.is_set():
                return
            bound = [f"{d.get('description', ('s', k))[1]}: {d['trigger_description'][1]}"
                     for k, d in res.get("shortcuts", ("", []))[1] if d.get("trigger_description", ("s", ""))[1]]
            self.state.emit(True, "; ".join(bound) if bound else "Ready. Choose the keys in your desktop's settings")
            while not stop.is_set():
                m = self._next(conn, 1.0)
                if m is None:
                    continue
                h = m.header.fields
                if h.get(3) == "Activated" and m.body and m.body[0] == session:
                    self.pressed.emit(str(m.body[1]))
                elif h.get(3) == "Closed" and h.get(1) == session:
                    self.state.emit(False, "The desktop closed the shortcuts")
                    return
        except Exception as e:                    # noqa: BLE001 - a desktop without this portal is no error
            text = str(e) or type(e).__name__
            if "interface" in text.lower() or "unknown" in text.lower() or "not provided" in text.lower():
                text = "This desktop has no portal for global shortcuts"
            self.state.emit(False, text)
        finally:
            conn.close()

    @staticmethod
    def _next(conn, timeout: float):
        try:
            return conn.receive(timeout=timeout)
        except TimeoutError:
            return None
