"""Painel web local (http://127.0.0.1:8777) — só biblioteca padrão, sem dependências extras."""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import socket
import logging
import os
import re
import sqlite3
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from acesso import COOKIE, LOGIN_HTML, SESSION_S, Access
from extractors import PLATFORMS
from media import Media
from search import enrich as enrich_profile
from search import exists as profile_exists
from search import search as search_profiles

log = logging.getLogger("painel")
HOST, PORT = "127.0.0.1", 8777
BIND = "0.0.0.0"   # aceita conexões da rede local (celular no mesmo Wi-Fi)
URL = f"http://{HOST}:{PORT}"
HTML_FILE = Path(__file__).with_name("painel.html")


def lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("8.8.8.8", 80))   # não envia nada; só descobre o IP da placa de rede
            return sk.getsockname()[0]
    except OSError:
        return None


def open_in_explorer(path: Path, select: bool = False) -> None:
    if os.name == "nt":
        if select and path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path if path.is_dir() else path.parent))


def make_handler(settings, db, recorder, watcher):
    media = Media(settings, recorder.ffmpeg, db.get_auth)
    access = Access(settings.path("db_path").with_name("acesso.json"))

    def deco_recs(recs):
        now = time.time()
        for r in recs:
            if r["status"] == "gravando":
                r["duration_s"] = now - r["started_at"]
            r["thumb"] = media.thumb_version(r)
        return recs

    def play_path(rec) -> Path | None:
        fp = rec.get("final_path")
        if fp and Path(fp).exists():
            return Path(fp)
        wd = Path(rec.get("work_dir") or "")
        parts = sorted(wd.glob("part*.*")) if wd.is_dir() else []
        return parts[-1] if parts else None

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silencia log de acesso
            pass

        def _send(self, code=200, data=None, ctype="application/json; charset=utf-8", raw=None, cookie=None):
            body = raw if raw is not None else json.dumps(data, ensure_ascii=False, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _same_origin(self) -> bool:
            # bloqueia requisições vindas de outros sites abertos no navegador
            o = self.headers.get("Origin")
            return o is None or o == f"http://{self.headers.get('Host', '')}"

        def _is_local(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1")

        def _allowed_client(self) -> bool:
            # só aceita o próprio PC e aparelhos da rede local (Wi-Fi de casa)
            try:
                ip = ipaddress.ip_address(self.client_address[0])
                return ip.is_loopback or ip.is_private or ip.is_link_local
            except ValueError:
                return False

        def _authorized(self) -> bool:
            # o próprio PC entra direto; os outros aparelhos precisam da senha
            return self._is_local() or access.valid(self.headers.get("Cookie"))

        def _send_file(self, path: Path):
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            rng = self.headers.get("Range")
            m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(1024 * 1024, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        # ---------------------------------------------------------------- GET
        def do_GET(self):
            if not self._allowed_client():
                return self._send(403, {"error": "acesso só pela rede local"})
            if not self._authorized():
                if self.path in ("/", "/index.html"):
                    return self._send(raw=LOGIN_HTML.encode(), ctype="text/html; charset=utf-8")
                return self._send(401, {"error": "Entre com a senha do painel."})
            if self.path in ("/", "/index.html"):
                return self._send(raw=HTML_FILE.read_bytes(), ctype="text/html; charset=utf-8")
            u = urlparse(self.path)
            if u.path == "/api/recordings":
                qs = parse_qs(u.query)
                tid = qs.get("target", [None])[0]
                limit = min(int(qs.get("limit", ["60"])[0]), 500)
                recs = deco_recs(db.list_recordings(limit, int(tid) if tid and tid.isdigit() else None))
                return self._send(data={"recordings": recs})
            if u.path == "/api/search":
                qs = parse_qs(u.query)
                res = search_profiles(settings, qs.get("q", [""])[0], (qs.get("platform", [""])[0] or "").lower())
                known = set()
                for t in db.list_targets():
                    known.add((t["platform"], t["handle"].lower()))
                    if t.get("url"):
                        known.add((t["platform"], t["url"].rstrip("/").split("/")[-1].lstrip("@").lower()))
                for r in res:
                    r["added"] = (r["platform"], str(r["handle"]).lstrip("@").lower()) in known \
                        or (r["platform"], str(r["handle"]).lower()) in known
                return self._send(data={"results": res})
            if u.path == "/api/enrich":
                qs = parse_qs(u.query)
                g = lambda k: (qs.get(k, [""])[0] or "").strip()
                if g("platform") not in PLATFORMS or not g("handle"):
                    return self._send(400, {"error": "parâmetros"})
                return self._send(data=enrich_profile(settings, db, media, g("platform"), g("handle"), g("url") or None))
            m = re.fullmatch(r"/api/recordings/(\d+)/file", u.path)
            if m:
                rec = next((r for r in db.list_recordings(500) if r["id"] == int(m.group(1))), None)
                path = play_path(rec) if rec else None
                if path and path.exists():
                    return self._send_file(path)
                return self._send(404, {"error": "arquivo não encontrado"})
            m = re.fullmatch(r"/api/(thumb|avatar)/(\d+)\.jpg", u.path)
            if m:
                f = (media.thumb_path if m.group(1) == "thumb" else media.avatar_path)(int(m.group(2)))
                if f.exists():
                    return self._send(raw=f.read_bytes(), ctype="image/jpeg")
                return self._send(404, {"error": "sem imagem"})
            if self.path == "/api/state":
                recs = deco_recs(db.list_recordings(40))
                targets = db.list_targets()
                for t in targets:
                    t["avatar"] = media.avatar_version(t)
                return self._send(data={
                    "targets": targets,
                    "counts": {r["target_id"]: r["n"] for r in db._all(
                        "SELECT target_id, COUNT(*) AS n FROM recordings "
                        "WHERE status NOT IN ('vazia','apagada_cota') GROUP BY target_id")},
                    "recordings": recs,
                    "recording_ids": recorder.active_ids(),
                    "quota": recorder.quota.stats(),
                    "platforms": PLATFORMS,
                    "lan_url": f"http://{lan_ip()}:{PORT}" if lan_ip() else None,
                    "is_local": self._is_local(),
                    "has_password": access.has_password(),
                    "auth": {p: bool(db.get_auth(p)) for p in PLATFORMS},
                })
            if self.path == "/api/log":
                f = settings.path("log_dir") / "app.log"
                lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()[-120:] if f.exists() else []
                return self._send(data={"lines": lines})
            self._send(404, {"error": "não encontrado"})

        # --------------------------------------------------------------- POST
        def do_POST(self):
            if not self._allowed_client() or not self._same_origin():
                return self._send(403, {"error": "origem bloqueada"})
            if self.path != "/api/login" and not self._authorized():
                return self._send(401, {"error": "Entre com a senha do painel."})
            try:
                if int(self.headers.get("Content-Length") or 0) > 1024 * 1024:
                    self.close_connection = True
                    return self._send(413, {"error": "Requisição grande demais."})
                b = self._body()
                p = self.path
                if p == "/api/login":
                    token, why = access.login(self.client_address[0], str(b.get("password") or ""))
                    if not token:
                        return self._send(403, {"error": why})
                    return self._send(data={"ok": True}, cookie=f"{COOKIE}={token}; Path=/; Max-Age={SESSION_S}; "
                                                                "HttpOnly; SameSite=Lax")
                if p == "/api/password":
                    if not self._is_local():
                        return self._send(403, {"error": "A senha só pode ser trocada no PC."})
                    try:
                        access.set_password(str(b.get("password") or ""))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(data={"ok": True})
                if p == "/api/targets":
                    plat = (b.get("platform") or "").lower()
                    handle = (b.get("handle") or "").strip()
                    if plat not in PLATFORMS or not handle:
                        return self._send(400, {"error": "Informe plataforma e perfil."})
                    ok, why = profile_exists(settings, db, plat, handle, (b.get("url") or "").strip() or None)
                    if ok is False:
                        return self._send(404, {"error": why or "Esse perfil não existe."})
                    try:
                        tid = db.add_target(plat, handle, (b.get("url") or "").strip() or None,
                                            (b.get("label") or "").strip() or None)
                    except sqlite3.IntegrityError:
                        return self._send(409, {"error": "Esse perfil já está cadastrado."})
                    return self._send(data={"id": tid})
                m = re.fullmatch(r"/api/targets/(\d+)/(toggle|remove|check)", p)
                if m:
                    tid, act = int(m.group(1)), m.group(2)
                    t = db.get_target(tid)
                    if not t:
                        return self._send(404, {"error": "alvo não existe"})
                    if act == "toggle":
                        db.set_active(tid, not t["active"])
                    elif act == "remove":
                        recorder.stop(tid)
                        db.remove_target(tid)
                    elif act == "check":
                        watcher.check_now(tid)
                    return self._send(data={"ok": True})
                m = re.fullmatch(r"/api/recordings/(\d+)/play", p)
                if m:
                    rec = next((r for r in db.list_recordings(500) if r["id"] == int(m.group(1))), None)
                    path = play_path(rec) if rec else None
                    if path and os.name == "nt":
                        os.startfile(str(path))
                        return self._send(data={"ok": True})
                    return self._send(404, {"error": "arquivo não encontrado"})
                m = re.fullmatch(r"/api/recordings/(\d+)/open", p)
                if m:
                    rec = next((r for r in db.list_recordings(500) if r["id"] == int(m.group(1))), None)
                    path = Path((rec or {}).get("final_path") or (rec or {}).get("work_dir") or "")
                    if rec and path.exists():
                        open_in_explorer(path, select=True)
                        return self._send(data={"ok": True})
                    return self._send(404, {"error": "arquivo não encontrado"})
                if p == "/api/auth":
                    plat = (b.get("platform") or "").lower()
                    cookies = (b.get("cookies") or "").strip().strip('"') or None
                    if cookies and not os.path.isfile(cookies):
                        return self._send(400, {"error": "Arquivo de cookies não encontrado."})
                    hdrs = {}
                    for line in (b.get("headers") or "").splitlines():
                        k, _, v = line.partition(":")
                        if k.strip() and v.strip():
                            hdrs[k.strip()] = v.strip()
                    db.set_auth(plat, os.path.abspath(cookies) if cookies else None, hdrs)
                    return self._send(data={"ok": True})
                if p == "/api/open-folder":
                    open_in_explorer(settings.path("output_dir"))
                    return self._send(data={"ok": True})
                if p == "/api/shutdown":
                    self._send(data={"ok": True})
                    watcher.stop()
                    return
                self._send(404, {"error": "não encontrado"})
            except Exception as e:
                log.exception("Erro no painel")
                self._send(500, {"error": str(e)})

    return H


def open_panel_window() -> None:
    webbrowser.open(URL)


def serve(settings, db, recorder, watcher) -> None:
    httpd = ThreadingHTTPServer((BIND, PORT), make_handler(settings, db, recorder, watcher))
    threading.Thread(target=httpd.serve_forever, daemon=True, name="painel").start()
    ip = lan_ip()
    log.info("Painel em %s%s", URL, f" | no celular (mesmo Wi-Fi): http://{ip}:{PORT}" if ip else "")
    open_panel_window()
    while not watcher._stop.wait(0.5):
        pass
    httpd.shutdown()
