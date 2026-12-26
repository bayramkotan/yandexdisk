"""A pretend desktop portal on a private session bus: accepts the shortcuts and presses one."""
import sys
import time

from jeepney import HeaderFields, MessageType, new_error, new_method_return, new_signal
from jeepney import DBusAddress, message_bus
from jeepney.io.blocking import open_dbus_connection

BUS, PATH = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
conn = open_dbus_connection(bus="SESSION")
conn.send_and_get_reply(message_bus.RequestName(BUS))
print("ready", flush=True)
refuse = "refuse" in sys.argv


def response(client, token, results, code=0):
    path = f"{PATH}/request/{client[1:].replace('.', '_')}/{token}"
    time.sleep(0.1)
    sig = new_signal(DBusAddress(path, interface="org.freedesktop.portal.Request"), "Response", "ua{sv}",
                     (code, results))
    conn.send(sig)
    return path


while True:
    m = conn.receive()
    f = m.header.fields
    if m.header.message_type != MessageType.method_call:
        continue
    member, client = f[HeaderFields.member], f[HeaderFields.sender]
    if member == "CreateSession":
        opt = m.body[0]
        token = opt["handle_token"][1]
        session = f"{PATH}/session/{client[1:].replace('.', '_')}/{opt['session_handle_token'][1]}"
        conn.send(new_method_return(m, "o", (f"{PATH}/request/{client[1:].replace('.', '_')}/{token}",)))
        response(client, token, {"session_handle": ("s", session)})
    elif member == "BindShortcuts":
        session, wish, _parent, opt = m.body
        token = opt["handle_token"][1]
        conn.send(new_method_return(m, "o", (f"{PATH}/request/{client[1:].replace('.', '_')}/{token}",)))
        got = [(k, {"description": d["description"], "trigger_description": ("s", "Ctrl+Alt+Y" if k == "sync" else "")})
               for k, d in wish]
        response(client, token, {} if refuse else {"shortcuts": ("a(sa{sv})", got)}, 1 if refuse else 0)
        if not refuse:
            time.sleep(0.2)
            conn.send(new_signal(DBusAddress(PATH, interface="org.freedesktop.portal.GlobalShortcuts"), "Activated",
                                 "osta{sv}", (session, "sync", 1, {})))
    else:
        conn.send(new_error(m, "org.freedesktop.DBus.Error.UnknownMethod"))
