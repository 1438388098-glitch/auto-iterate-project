"""Read-only observation dashboard: lifecycle (spawn/probe/stop), the local
HTTP server, snapshot caching. Hard rule: dashboard problems must never block
the iteration loop — callers wrap ensure_dashboard in try/except. Liveness is
pid + a 127.0.0.1 port connect (see info_alive): a recycled pid on a dead
server no longer blocks respawn."""

import json
import os
import platform
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
try:
    from http.server import ThreadingHTTPServer
except ImportError:  # Python < 3.7
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True
        allow_reuse_address = True
from pathlib import Path

from . import io


IDLE_TIMEOUT_SECONDS = 30 * 60
SNAPSHOT_TTL_SECONDS = 2.0


class _DashboardHTTPServer(ThreadingHTTPServer):
    """HTTPServer minus the fqdn lookup in server_bind. The stock
    HTTPServer.server_bind calls socket.getfqdn(host), whose gethostbyaddr
    path decodes the machine name through the active ANSI code page — on
    hosts whose computer name is not representable there (CJK punctuation in
    this machine's name, for one) it raises UnicodeDecodeError and the panel
    dies at bind time, even though nothing served here reads server_name.
    Bind plain and store the literal host."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def _info_path(repo):
    return Path(repo) / io.AUTOPILOT_DIR / "dashboard.json"


def write_info(repo, info):
    """Persist the server's lifecycle info (pid/port/started_at/opened) as
    plain JSON. Deliberately not io.save_json: a torn or corrupt file must
    degrade to read_info() → None, never SystemExit like io.load_json.
    Atomic tmp+replace with a UNIQUE mkstemp name (io.save_json precedent):
    a fixed ".json.tmp" let two concurrent spawns clobber each other's temp
    file and os.replace publish a torn record (轮 16 candidate-312)."""
    path = _info_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(info))
        os.replace(tmp_name, str(path))
    except OSError:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_info(repo):
    """Return the recorded dashboard info dict, or None when the file is
    missing, unreadable, corrupt, or not a JSON object (a hand-edited `[]`
    must degrade, not crash info_alive/stop_server). Never raises."""
    path = _info_path(repo)
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def info_alive(repo):
    """True when the recorded server is actually serving: pid lives AND the
    recorded port accepts a TCP connect on 127.0.0.1 (cheap, 0.3s timeout).
    The socket probe closes the pid-reuse window in the module docstring —
    a recycled pid on a dead server no longer blocks respawn. Probe trouble
    fails closed to False only when the port is configured and refused; a
    missing port falls back to the pid check alone. A record carrying
    ANOTHER host's hostname (dashboard.json on a shared disk) is treated as
    alive: the local pid probe is meaningless for a foreign pid number, so
    the reap verdict is only trusted same-host (same rule as the run lock,
    io._acquire_lock). Records without the field predate it and stay
    trusted as local."""
    info = read_info(repo)
    if not info:
        return False
    hostname = info.get("hostname")
    if hostname and hostname != platform.node():
        return True
    if not io._pid_alive(info.get("pid")):
        return False
    port = info.get("port")
    if not isinstance(port, int) or not (0 < port < 65536):
        return True
    import socket
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=0.3)
        sock.close()
        return True
    except OSError:
        return False


def _unlink_info(repo):
    """Remove the info file, tolerating absence and Windows handle-release
    races (a just-killed server's open handle turns unlink into
    PermissionError; the stale record is re-checked by info_alive, so a
    failed removal is non-fatal). The 3.8 unlink keyword is off-limits:
    README pins the helper to Python 3.6+ (candidate-395)."""
    try:
        _info_path(repo).unlink()
    except OSError:
        pass


def clear_stale_info(repo):
    """Drop the info file when its server is gone, so ensure/spawn never
    mistake a dead server's record for a live one."""
    if _info_path(repo).exists() and not info_alive(repo):
        _unlink_info(repo)


def _kill_server_pid(pid):
    """Best-effort kill returning True when the OS accepted it. taskkill's
    exit code is the only failure signal on Windows (access denied, pid
    already gone); POSIX os.kill reports failure by raising OSError."""
    if sys.platform == "win32":
        # taskkill 输出无需回读：3.6 无一键捕获 kwargs，显式 PIPE（candidate-395）
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                creationflags=io.no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def stop_server(repo):
    """Kill the recorded server (taskkill /F on Windows, SIGTERM elsewhere)
    and remove the info file only once the kill was accepted. Returns False
    when nothing is recorded or the stop did not happen. A liveness probe
    runs before the kill (wave16 candidate-433): after a reboot a recycled
    PID must not be force-killed by `dashboard --stop`. A failed kill KEEPS
    the info file and audits a WARN into log.jsonl — the record was just
    proven to describe a live, unkilled server, and deleting it would hide
    that fact and let a respawn strand the old process. A record from
    another host is never killed from here: its pid number is meaningless
    locally and taskkill could hit an unrelated process."""
    info = read_info(repo)
    if not info:
        return False
    hostname = info.get("hostname")
    if hostname and hostname != platform.node():
        print(
            "[ERROR] dashboard.json records a server on host {} (pid {}). Refusing to stop "
            "it from host {}: the pid number is meaningless across machines and killing it "
            "could hit an unrelated local process. Remove {} manually if that run is "
            "dead.".format(hostname, info.get("pid"), platform.node(), _info_path(repo)),
            file=sys.stderr,
        )
        return False
    if not info_alive(repo):
        _unlink_info(repo)
        return True
    if not _kill_server_pid(info.get("pid")):
        io.append_log(
            repo, "dashboard", "warn",
            reason="stop_server kill failed", pid=info.get("pid"),
        )
        print(
            "[WARN] Could not kill the dashboard server (pid {}); the info file was kept "
            "for a later retry.".format(info.get("pid")),
            file=sys.stderr,
        )
        return False
    _unlink_info(repo)
    return True


def spawn_server(repo, config):
    """Start `autopilot dashboard --serve` as a detached process and wait for
    it to write its own dashboard.json (≤5s). Returns the new info or None.
    The info != base_info comparison guards against reading our own stale
    record from a previous dead server; a same-instant third-party write
    could still slip through, but callers re-probe the pid (accepted for v1)."""
    dash = config.get("dashboard") or {}
    entry = Path(__file__).resolve().parent.parent / "autopilot_state.py"
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    base_info = read_info(repo)
    subprocess.Popen(
        [sys.executable, str(entry), "dashboard", "--serve",
         "--repo", str(repo), "--port", str(dash.get("port", 0))],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs,
    )
    deadline = time.time() + 5.0
    while time.time() < deadline:
        info = read_info(repo)
        if info and info != base_info:   # 新进程写了自己的 info
            return info
        time.sleep(0.1)
    return None


def ensure_dashboard(repo, config):
    """begin-round hook: start the dashboard once if enabled. Never raises —
    the caller still wraps this in try/except and logs a warning."""
    dash = config.get("dashboard") or {}
    if not dash.get("enabled"):
        return None
    try:
        clear_stale_info(repo)
        if info_alive(repo):
            return read_info(repo)
        spawned = spawn_server(repo, config)
        if spawned is None:
            # spawn 失败原先是静默 None——调用方的错误日志只在异常路径触发，
            # 面板「为什么没起来」无处可查（轮 15 候选 304）。
            io.append_log(repo, "dashboard", "warn",
                          reason="spawn_server returned None (timeout or config rejected)")
        return spawned
    except Exception as exc:
        io.append_log(repo, "dashboard", "warn",
                      reason="ensure failed: {}".format(str(exc)[:200]))
        return None


# ---- HTTP server (Task 8) ----

# 单槽快照缓存：serve() 每进程只服务一个 repo，槽位足够。key 是受监视文件的
# mtime_ns 元组（缺失文件记 None，no-run repo 也能稳定命中）；TTL 兜底约束
# key 看不见的变化的陈旧上限。
_snapshot_cache = {"key": None, "snapshot": None, "at": 0.0}


def invalidate_snapshot_cache():
    """Force the next get_snapshot() to rebuild. The mtime key already
    self-invalidates when a watched file is rewritten; this is the explicit
    seam for callers/tests that know state changed another way."""
    _snapshot_cache["key"] = None


def _cache_key(repo):
    from . import dashboard_data as dd
    # Exactly the files build_snapshot reads (analysis.json is legacy state
    # the pipeline never consumes; the narrative .md files it does), plus git
    # HEAD — a pure commit without a state rewrite must not serve a stale
    # growth walk (design §2.3).
    # log.jsonl 也在键里（wave16 candidate-431）：轮中的 105 个 append_log
    # 调用点不改 state.json，漏掉它会让「运行事件」面板整轮冻结。
    names = (io.STATE_FILENAME, io.BACKLOG_FILENAME, io.CONFIG_FILENAME,
             io.LOG_FILENAME, "last-summary.md", "retrospective.md")
    mtimes = []
    for name in names:
        p = dd._autopilot_dir(repo) / name
        try:
            mtimes.append(p.stat().st_mtime_ns)
        except OSError:
            mtimes.append(None)
    head = io.run_git(repo, "rev-parse", "--verify", "-q", "HEAD")
    head_sha = head.stdout.strip().splitlines()[0].strip() if head.returncode == 0 and head.stdout else None
    # 30s 时钟桶（wave16 candidate-431）：remaining/deadline 是构建时刻的
    # 墙钟值，不进键就随同键快路径停走。桶粒度 = 倒计时最小刷新粒度。
    clock_bucket = int(time.time() // 30)
    return (tuple(mtimes), head_sha, clock_bucket)


_snapshot_lock = threading.Lock()


def get_snapshot(repo):
    """build_snapshot with a one-slot cache: repeated browser polling between
    state writes returns the identical dict (stable generated_at) instead of
    re-running the growth pipeline per request; a changed mtime or the TTL
    (SNAPSHOT_TTL_SECONDS) triggers one rebuild. The TTL short-circuit runs
    BEFORE the cache key: a fresh cached hit must not pay the rev-parse
    spawn that _cache_key costs on every poll (field-test round 12). The
    whole check-and-build is serialized under one lock — ThreadingHTTPServer
    serves each request on its own thread, and two concurrent misses used to
    run the full pipeline twice and publish torn key/snapshot pairs (轮 16
    candidate-313)."""
    now = time.time()
    with _snapshot_lock:
        if _snapshot_cache["key"] is not None and _snapshot_cache["snapshot"] is not None \
                and now - _snapshot_cache["at"] < SNAPSHOT_TTL_SECONDS:
            return _snapshot_cache["snapshot"]
        key = _cache_key(repo)
        if _snapshot_cache["key"] == key and _snapshot_cache["snapshot"] is not None:
            # Same key past the TTL: every input the pipeline reads is in the
            # key, so a rebuild would produce identical output — refresh the
            # window instead of re-running the pipeline.
            _snapshot_cache.update(at=now)
            return _snapshot_cache["snapshot"]
        from . import dashboard_data as dd
        snapshot = dd.build_snapshot(repo)
        _snapshot_cache.update(key=key, snapshot=snapshot, at=now)
        return snapshot


def _make_handler(repo):
    page_path = Path(__file__).resolve().parent / "dashboard.html"

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_allowed(self):
            # Basic DNS-rebinding guard for the localhost-only read-only panel.
            host_header = (self.headers.get("Host") or "").strip().lower()
            if not host_header:
                return True
            if host_header.startswith("["):
                hostname = host_header.split("]", 1)[0] + "]"
            else:
                hostname = host_header.split(":", 1)[0]
            return hostname in ("127.0.0.1", "localhost", "[::1]")

        def do_GET(self):
            if not self._host_allowed():
                self._send(403, b'{"error": "forbidden-host"}', "application/json")
                return
            Handler.last_request_at = time.time()
            if self.path == "/" or self.path.startswith("/?"):
                # 每请求现读磁盘：改页面无需重启服务器，也无需预缓存。
                self._send(200, page_path.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/snapshot":
                try:
                    body = json.dumps(get_snapshot(repo), ensure_ascii=False).encode("utf-8")
                    self._send(200, body, "application/json; charset=utf-8")
                # (Exception, SystemExit): io.load_json's corrupt-file guard
                # raises SystemExit (BaseException) — it must degrade to this
                # 500 JSON, not kill the request thread with a traceback.
                except (Exception, SystemExit) as err:
                    body = json.dumps({"error": "internal", "detail": str(err)}).encode("utf-8")
                    self._send(500, body, "application/json; charset=utf-8")
            else:
                self._send(404, b'{"error": "not-found"}', "application/json")

        def log_message(self, *args):                         # 静默访问日志
            pass

    Handler.last_request_at = time.time()
    return Handler


def _bind_server(host, port, handler, retries=3):
    """Bind with recovery: an explicit port that is taken falls back to a
    random free port (up to `retries` attempts) instead of dying — the
    panel is optional and must come up (design §5). `port=0` lets the OS
    pick and cannot collide. Binds through _DashboardHTTPServer so the
    fqdn-free server_bind applies to every entry point."""
    last_err = None
    for attempt in range(max(1, retries)):
        try:
            return _DashboardHTTPServer((host, port), handler)
        except OSError as err:
            last_err = err
            if port == 0:
                break
            port = 0
    raise last_err


def _server_hostname():
    """Hostname recorded into dashboard.json. platform.node() degrades to ''
    when the name is undeterminable instead of raising — the fqdn/gethostbyaddr
    family can raise UnicodeDecodeError for names outside the active ANSI code
    page (see _DashboardHTTPServer for the bind-time twin of this problem).
    An empty value is written as-is: readers treat it as unknown/local."""
    return platform.node()


def start_in_thread(repo, host="127.0.0.1"):
    """Test/dev entry: serve on a random port in a daemon thread. Returns
    (server, port) — caller must server.shutdown()."""
    handler = _make_handler(repo)
    server = _bind_server(host, 0, handler)
    port = server.server_address[1]
    write_info(repo, {"pid": os.getpid(), "port": port,
                      "started_at": io.now_iso(), "opened": False,
                      "hostname": _server_hostname()})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def serve(repo, port=0, auto_open=True, host="127.0.0.1"):
    """Blocking entry for `autopilot dashboard --serve`: write dashboard.json,
    open the browser once, serve requests from a daemon thread, and self-exit
    after IDLE_TIMEOUT_SECONDS without a request (main-thread watchdog, every
    60s; last_request_at starts at server start, so a never-visited server
    also retires). Exit path shuts the server down, closes the socket and
    removes the info file."""
    handler = _make_handler(repo)
    server = _bind_server(host, port, handler)
    port = server.server_address[1]
    write_info(repo, {"pid": os.getpid(), "port": port,
                      "started_at": io.now_iso(), "opened": False,
                      "hostname": _server_hostname()})
    # Serve BEFORE auto_open: webbrowser.open can block seconds while the
    # browser process spawns — the socket must already accept connections.
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if auto_open:
        import webbrowser
        try:
            webbrowser.open("http://{}:{}/".format(host, port))
        except Exception as err:
            # Headless/unattended hosts: stay silent on stderr, leave a trail.
            # This server process appends through io.append_log concurrently
            # with the main process — the accepted rotation race is documented
            # in io.append_log; do not add locking here (audit trail, not a
            # ledger).
            try:
                io.append_log(repo, "dashboard", "warn", reason="auto_open failed", detail=str(err))
            except Exception:
                pass
    while True:
        time.sleep(60)
        if time.time() - server.RequestHandlerClass.last_request_at > IDLE_TIMEOUT_SECONDS:
            break
    server.shutdown()
    server.server_close()
    _unlink_info(repo)
