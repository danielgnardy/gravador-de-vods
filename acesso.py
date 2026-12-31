"""Senha do painel para outros aparelhos da rede. No próprio PC o acesso continua direto."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

COOKIE = "gravador_sessao"
SESSION_S = 30 * 24 * 3600    # validade do login (também termina ao fechar o programa)
MIN_LEN = 8
MAX_LEN = 128
MAX_FAILS, BLOCK_S = 5, 300   # 5 erros seguidos bloqueiam o aparelho por 5 minutos


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)


class Access:
    def __init__(self, file: Path):
        self.file = file          # guarda só o hash, nunca a senha
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self._fails: dict[str, tuple[int, float]] = {}

    def has_password(self) -> bool:
        return self.file.exists()

    def set_password(self, password: str) -> None:
        if not MIN_LEN <= len(password) <= MAX_LEN:
            raise ValueError(f"A senha precisa ter de {MIN_LEN} a {MAX_LEN} caracteres.")
        salt = secrets.token_bytes(16)
        data = {"salt": salt.hex(), "hash": _hash(password, salt).hex()}
        with self._lock:
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.file)
            self._sessions.clear()    # trocar a senha desconecta todos os aparelhos
            self._fails.clear()

    def login(self, ip: str, password: str) -> tuple[str | None, str]:
        """Devolve (token, "") se a senha confere, ou (None, motivo)."""
        with self._lock:              # uma tentativa por vez
            now = time.time()
            n, last = self._fails.get(ip, (0, 0.0))
            if now - last >= BLOCK_S:
                n = 0
            if n >= MAX_FAILS:
                return None, "Muitas tentativas. Aguarde 5 minutos."
            if not self.file.exists():
                return None, "Crie a senha primeiro, no painel aberto no PC."
            data = json.loads(self.file.read_text(encoding="utf-8"))
            ok = len(password) <= MAX_LEN and hmac.compare_digest(
                _hash(password, bytes.fromhex(data["salt"])), bytes.fromhex(data["hash"]))
            if not ok:
                self._fails[ip] = (n + 1, now)
                return None, "Senha incorreta."
            self._fails.pop(ip, None)
            self._sessions = {t: e for t, e in self._sessions.items() if e > now}
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now + SESSION_S
            return token, ""

    def valid(self, cookie_header: str | None) -> bool:
        for part in (cookie_header or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                with self._lock:
                    return self._sessions.get(v, 0) > time.time()
        return False


LOGIN_HTML = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Gravador de VODs</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0e0e12;color:#eee;font:16px system-ui,sans-serif}
form{width:min(320px,85vw);display:grid;gap:12px}h1{font-size:20px;margin:0}
input,button{font:inherit;padding:12px;border-radius:8px;border:1px solid #3a3a44;background:#1a1a21;color:#eee}
button{background:#e8590c;border:0;font-weight:600}#e{color:#ff8787;min-height:1.4em}
</style></head><body><form id="f"><h1>Gravador de VODs</h1><label for="p">Senha do painel</label>
<input id="p" type="password" autocomplete="current-password" maxlength="128" required autofocus>
<button>Entrar</button><div id="e" role="alert"></div></form><script>
const $=i=>document.getElementById(i);
$("f").onsubmit=async ev=>{ev.preventDefault();$("e").textContent="";
try{const r=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({password:$("p").value})});if(r.ok){location.replace("/");return}
$("e").textContent=(await r.json()).error||"Erro"}catch{$("e").textContent="Sem conexão com o PC."}}
</script></body></html>"""
