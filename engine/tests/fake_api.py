"""A pretend Yandex Disk: the REST calls the engine uses, over real HTTP, with faults on demand."""
import hashlib
import json
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Fake:
    def __init__(self):
        self.lock = threading.RLock()
        self.tree = {"/": None}                  # path -> None for a folder, bytes for a file
        self.trash = []
        self.ops = {}
        self.targets = {}
        self.calls = []
        self.token = "good"
        self.fail = []                           # list of (method, part of the url, code, times left)
        self.late = 0.0                          # uploads answer 202 and appear this much later
        self.total_lie = 0                       # listings claim this many more items
        self.lose_answer = 0                     # uploads arrive, but the connection drops before the answer
        self.revisions = True                    # the disk tells its revision number
        self.modified = {}                       # path -> time in listings
        self.hook = None                         # called with (method, path) before a request is served
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def out(self, code, data=None, raw=None):
                body = raw if raw is not None else json.dumps(data).encode() if data is not None else b""
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def go(self):
                u = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(u.query))
                n = int(self.headers.get("Content-Length") or 0)
                body = b""
                while len(body) < n:
                    part = self.rfile.read(n - len(body))
                    if not part:
                        self.close_connection = True
                        return
                    body += part
                if fake.hook:
                    fake.hook(self.command, u.path, q)
                with fake.lock:
                    fake.calls.append((self.command, u.path, q))
                    for f in fake.fail:
                        if f[0] == self.command and f[1] in self.path and f[3] > 0:
                            f[3] -= 1
                            return self.out(f[2], {"error": "Injected", "description": "injected"})
                    fake.serve(self, u.path, q, body)
            do_GET = do_PUT = do_POST = do_DELETE = go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    # ----- what tests use
    def put(self, path, data):
        with self.lock:
            cur = ""
            for part in path.strip("/").split("/")[:-1]:
                cur += "/" + part
                self.tree.setdefault(cur, None)
            self.tree[path] = data if isinstance(data, bytes) else data.encode()

    def rm(self, path):
        with self.lock:
            for p in [p for p in self.tree if p == path or p.startswith(path + "/")]:
                del self.tree[p]

    def files(self, root="/t"):
        with self.lock:
            return {p[len(root) + 1:]: v.decode() for p, v in self.tree.items()
                    if v is not None and p.startswith(root + "/")}

    def count(self, method, part):
        return sum(1 for m, p, _ in self.calls if m == method and part in p)

    # ----- the server
    def item(self, p):
        v = self.tree[p]
        d = {"name": p.rsplit("/", 1)[1], "path": "disk:" + p, "type": "dir" if v is None else "file"}
        if v is not None:
            d.update(md5=hashlib.md5(v).hexdigest(), size=len(v))
            if p in self.modified:
                d["modified"] = self.modified[p]
        return d

    def land(self, path, data, old):
        if self.late:
            time.sleep(self.late)
        with self.lock:
            self.tree[path] = data

    def serve(self, h, path, q, body):
        no = {"error": "DiskNotFoundError", "description": "not there"}
        if path.startswith("/up/"):
            target = self.targets.pop(path)
            if self.late:
                threading.Thread(target=self.land, args=(target, body, None), daemon=True).start()
                return h.out(202)
            self.tree[target] = body
            if self.lose_answer:
                self.lose_answer -= 1
                h.close_connection = True
                h.connection.close()
                return None
            return h.out(201)
        if path.startswith("/down/"):
            v = self.tree.get(urllib.parse.unquote(path[5:]))
            return h.out(200, raw=v) if v is not None else h.out(404, no)
        if h.headers.get("Authorization") != f"OAuth {self.token}":
            return h.out(401, {"error": "UnauthorizedError", "description": "bad token"})
        if path == "/":
            return h.out(200, {"revision": zlib.crc32(repr(sorted(self.tree.items())).encode())}
                         if self.revisions else {"total_space": 1})
        if path == "/trash/resources" and h.command == "DELETE":
            self.trash.clear()
            return h.out(204)
        p = "/" + q.get("path", "").strip("/")
        parent = p.rsplit("/", 1)[0] or "/"
        if path == "/resources/upload":
            if parent not in self.tree:
                return h.out(409, {"error": "DiskPathDoesntExistsError", "description": "no parent"})
            if p in self.tree and q.get("overwrite") != "true":
                return h.out(409, {"error": "DiskResourceAlreadyExistsError", "description": "exists"})
            key = f"/up/{len(self.calls)}"
            self.targets[key] = p
            return h.out(200, {"href": self.url + key, "method": "PUT", "templated": False})
        if path == "/resources/download":
            if self.tree.get(p) is None:
                return h.out(404, no)
            return h.out(200, {"href": self.url + "/down" + urllib.parse.quote(p), "method": "GET"})
        if path == "/resources/move":
            src = "/" + q["from"].strip("/")
            if src not in self.tree:
                return h.out(404, no)
            if p in self.tree or parent not in self.tree:
                return h.out(409, {"error": "x", "description": "exists or no parent"})
            for k in [k for k in self.tree if k == src or k.startswith(src + "/")]:
                self.tree[p + k[len(src):]] = self.tree.pop(k)
            return h.out(201, {"href": "x"})
        if path == "/operations":
            self.ops[q["id"]] -= 1
            return h.out(200, {"status": "in-progress" if self.ops[q["id"]] > 0 else "success"})
        if path == "/resources" and h.command == "PUT":
            if p in self.tree or parent not in self.tree:
                return h.out(409, {"error": "x", "description": "exists or no parent"})
            self.tree[p] = None
            return h.out(201, {"href": "x"})
        if p not in self.tree:
            return h.out(404, no)
        kids = sorted(k for k in self.tree if k != "/" and (k.rsplit("/", 1)[0] or "/") == p)
        if h.command == "DELETE":
            assert q.get("permanently") == "false"
            self.trash.append(p)
            for k in [k for k in self.tree if k == p or k.startswith(p + "/")]:
                del self.tree[k]
            if kids:
                self.ops["1"] = 2
                return h.out(202, {"href": "https://cloud-api.yandex.net/v1/disk/operations?id=1"})
            return h.out(204)
        d = self.item(p) if p != "/" else {"type": "dir"}
        if self.tree[p] is None:
            off, lim = int(q.get("offset", 0)), int(q.get("limit", 20))
            d["_embedded"] = {"items": [self.item(k) for k in kids[off:off + lim]],
                              "total": len(kids) + self.total_lie}
        return h.out(200, d)
