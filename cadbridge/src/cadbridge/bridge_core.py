# -*- coding: utf-8 -*-
"""CadBridge in-app core. Standard library only; runs on Python 2.7 and 3.

It runs INSIDE a host app (Blender, Revit via pyRevit) or inside the MCP server
(AutoCAD over COM). One request per TCP connection, localhost only:
    request : one JSON line {"token", "op", "code", "mode", "timeout"}
    response: one JSON line {"ok", "result", "stdout", "error", "traceback"}
Anyone holding the token can run arbitrary code in the host app. That is the
feature; the token file is created with owner-only permissions.
"""
from __future__ import print_function

import json
import os
import socket
import sys
import threading
import time
import traceback

try:
    import queue
except ImportError:  # Python 2
    import Queue as queue

try:
    text_type = unicode  # noqa: F821
except NameError:
    text_type = str

MAX_REQUEST = 4 * 1024 * 1024
MAX_TEXT = 100000


def home_dir():
    return os.environ.get("CADBRIDGE_HOME") or os.path.join(os.path.expanduser("~"), ".cadbridge")


def read_token(create=True):
    """Shared secret. Created once, mode 0600 on POSIX."""
    env = os.environ.get("CADBRIDGE_TOKEN")
    if env:
        return env.strip()
    path = os.path.join(home_dir(), "token")
    try:
        with open(path, "r") as handle:
            value = handle.read().strip()
        if value:
            return value
    except (IOError, OSError):
        pass
    if not create:
        return ""
    import binascii

    value = binascii.hexlify(os.urandom(24)).decode("ascii")
    try:
        if not os.path.isdir(home_dir()):
            os.makedirs(home_dir())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, value.encode("ascii"))
        finally:
            os.close(fd)
    except (IOError, OSError):  # lost a race: use the winner's token
        for _ in range(20):
            try:
                with open(path, "r") as handle:
                    existing = handle.read().strip()
                if existing:
                    return existing
            except (IOError, OSError):
                pass
            time.sleep(0.05)
    return value


def _same(a, b):
    import hmac

    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _clip(text):
    if text and len(text) > MAX_TEXT:
        return text[:MAX_TEXT] + u"\n... [truncated %d chars]" % (len(text) - MAX_TEXT)
    return text


class _Capture(object):
    def __init__(self):
        self.parts = []

    def write(self, data):
        if not isinstance(data, text_type):
            try:
                data = data.decode("utf-8", "replace")
            except Exception:
                data = repr(data)
        self.parts.append(data)
        return len(data)

    def flush(self):
        pass

    def isatty(self):
        return False

    def getvalue(self):
        return u"".join(self.parts)


def to_jsonable(value, depth=0):
    if value is None or isinstance(value, (bool, int, float)) or isinstance(value, text_type):
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            return repr(value)
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if depth > 10:
        return _repr(value)
    if isinstance(value, dict):
        return dict((_repr(k).strip("'") if not isinstance(k, text_type) else k,
                     to_jsonable(v, depth + 1)) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v, depth + 1) for v in value]
    return _repr(value)


def _repr(value):
    try:
        return repr(value)
    except Exception:
        return "<unprintable %s>" % type(value).__name__


def run_script(code, namespace, wrap=None):
    """Exec ``code`` in ``namespace``. Result = variable ``result`` if set, else
    the value of the last expression. Returns the response dict."""
    import ast

    capture = _Capture()
    old_out, old_err = sys.stdout, sys.stderr
    started = time.time()
    response = {"ok": True}
    namespace.pop("result", None)

    def body():
        tree = ast.parse(code, "<cadbridge>", "exec")
        tail = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            tail = compile(ast.Expression(tree.body.pop().value), "<cadbridge>", "eval")
        exec(compile(tree, "<cadbridge>", "exec"), namespace)
        value = eval(tail, namespace) if tail is not None else None
        return namespace["result"] if "result" in namespace else value

    sys.stdout = sys.stderr = capture
    try:
        value = wrap(body) if wrap else body()
        response["result"] = to_jsonable(value)
    except BaseException as error:  # SystemExit from a script must not kill the app
        response["ok"] = False
        response["error"] = "%s: %s" % (type(error).__name__, error)
        response["traceback"] = _clip(traceback.format_exc())
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    response["stdout"] = _clip(capture.getvalue())
    response["elapsed_ms"] = int((time.time() - started) * 1000)
    return response


class _Job(object):
    def __init__(self, work):
        self.work, self.done, self.cancelled, self.response = work, threading.Event(), False, None

    def run(self):
        if self.cancelled:
            return
        try:
            self.response = self.work()
        except BaseException as error:
            self.response = {"ok": False, "error": "%s: %s" % (type(error).__name__, error)}
        self.done.set()


class Bridge(object):
    """Localhost listener that runs scripts on the host's main thread.

    app        short id, e.g. "blender"
    port       TCP port on 127.0.0.1
    namespace  dict, or callable returning a dict, of names scripts can use
    wrap       wrap(fn) runs fn inside an undo step / transaction (modify mode only)
    wake       optional wake(); must make the host call bridge.pump() on its main
               thread soon. Leave None when a host timer already calls pump().
    """

    def __init__(self, app, port, namespace=None, wrap=None, wake=None, info=None, log=None):
        self.app, self.port = app, int(port)
        self.namespace = {"__name__": "__cadbridge__"}
        self._ns_source = namespace
        self.wrap, self.wake, self.info = wrap, wake, info
        self.log = log or (lambda message: None)
        self._jobs = queue.Queue()
        self._sock = None
        self._running = False

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", 0), 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.port))
            sock.listen(8)
            sock.settimeout(0.5)
        except (socket.error, OSError) as error:
            sock.close()
            self.log("CadBridge: cannot listen on 127.0.0.1:%d (%s)" % (self.port, error))
            return False
        self._sock, self._running = sock, True
        thread = threading.Thread(target=self._serve, name="cadbridge-" + self.app)
        thread.daemon = True
        thread.start()
        self.log("CadBridge: %s listening on 127.0.0.1:%d" % (self.app, self.port))
        return True

    def stop(self):
        self._running = False
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()

    def pump(self, budget=20):
        """Run queued scripts. Call on the host's main thread."""
        done = 0
        while done < budget:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            job.run()
            done += 1
        return done

    def _serve(self):
        while self._running and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except (socket.error, OSError):
                if self._running:
                    time.sleep(0.2)
                continue
            worker = threading.Thread(target=self._client, args=(conn,))
            worker.daemon = True
            worker.start()

    def _client(self, conn):
        try:
            conn.settimeout(10.0)
            data = b""
            while b"\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
                if len(data) > MAX_REQUEST:
                    return
            try:
                request = json.loads(data.split(b"\n", 1)[0].decode("utf-8"))
            except Exception:
                return
            if not isinstance(request, dict):
                return
            if not _same(text_type(request.get("token", "")), text_type(read_token())):
                response = {"ok": False, "error": "bad token"}
            else:
                response = self._route(request)
            conn.settimeout(30.0)
            conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
        except Exception:
            self.log("CadBridge: connection error\n" + traceback.format_exc())
        finally:
            conn.close()

    def _route(self, request):
        op = request.get("op", "ping")
        if op == "ping":
            reply = {"app": self.app, "port": self.port, "pid": os.getpid(),
                     "python": sys.version.split()[0]}
            try:
                extra = self.info() if callable(self.info) else self.info
                if extra:
                    reply.update(to_jsonable(extra))
            except Exception:
                pass
            return {"ok": True, "result": reply}
        if op == "exec":
            code = request.get("code")
            if not isinstance(code, (text_type, str)):
                return {"ok": False, "error": "missing code"}
            mode = "modify" if request.get("mode") == "modify" else "read"
            return self._on_main(lambda: self._exec(code, mode), float(request.get("timeout") or 60))
        return {"ok": False, "error": "unknown op %r" % (op,)}

    def _exec(self, code, mode):
        source = self._ns_source
        if source is not None:
            self.namespace.update(source() if callable(source) else source)
        return run_script(code, self.namespace, self.wrap if mode == "modify" else None)

    def _on_main(self, work, timeout):
        job = _Job(work)
        self._jobs.put(job)
        if self.wake:
            try:
                self.wake()
            except Exception:
                self.log("CadBridge: wake failed\n" + traceback.format_exc())
        if not job.done.wait(timeout):
            job.cancelled = True
            return {"ok": False, "error": "timed out after %ds waiting for the app (modal dialog "
                                          "open, or script still running?)" % int(timeout)}
        return job.response
