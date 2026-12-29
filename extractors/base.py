"""Interface base dos extratores.

Cada plataforma implementa:
  check_live(target)     -> CheckResult  (barato: só diz se está ao vivo)
  resolve_stream(target) -> StreamInfo   (URL gravável + headers; chamado a cada parte,
                                          porque URLs HLS/FLV costumam ter token curto)

Regra: nunca falhar em silêncio. Sessão/cookie expirado => LiveStatus.AUTH_REQUIRED
com mensagem dizendo o que renovar. Plataforma sem adaptador => UNSUPPORTED.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from urllib.parse import urlparse


class LiveStatus(str, Enum):
    ONLINE = "online"
    OFFLINE = "offline"
    AUTH_REQUIRED = "auth_required"
    UNSUPPORTED = "unsupported"
    ERROR = "error"


@dataclass
class CheckResult:
    status: LiveStatus
    title: str | None = None
    detail: str | None = None


@dataclass
class StreamInfo:
    url: str
    tool: str = "ffmpeg"            # ffmpeg (URL direta HLS/FLV) | streamlink (URL do canal)
    headers: dict = field(default_factory=dict)
    title: str | None = None


class StreamUnavailable(Exception):
    def __init__(self, status: LiveStatus, detail: str = ""):
        super().__init__(detail or status.value)
        self.status = status
        self.detail = detail


OFFLINE_HINTS = (
    "not currently live", "is offline", "not live", "offline", "no video formats",
    "will begin", "premieres in", "live event will", "no streams", "has ended",
)
NETWORK_HINTS = (
    "unable to open url", "connection", "timed out", "timeout", "proxy", "max retries",
    "name resolution", "getaddrinfo", "temporarily", "429", "too many requests",
)
AUTH_HINTS = (
    "login", "log in", "sign in", "cookies", "authentication", "private",
    "members-only", "age", "confirm you", "forbidden", "401", "403",
)


def classify_error(msg: str) -> LiveStatus:
    m = msg.lower()
    if "unsupported url" in m or "no plugin" in m:
        return LiveStatus.UNSUPPORTED
    if any(h in m for h in NETWORK_HINTS):
        return LiveStatus.ERROR   # rede/proxy/rate-limit => backoff, não é problema de sessão
    if any(h in m for h in OFFLINE_HINTS):
        return LiveStatus.OFFLINE
    if any(h in m for h in AUTH_HINTS):
        return LiveStatus.AUTH_REQUIRED
    return LiveStatus.ERROR


class BaseExtractor:
    platform: str = "base"
    url_template: str | None = None   # ex.: "https://www.twitch.tv/{handle}"
    needs_auth: bool = False          # True => exige cookies/headers cadastrados

    def __init__(self, settings, auth: dict | None = None):
        self.settings = settings
        self.auth = auth or {}

    # -- URL / auth -----------------------------------------------------
    def channel_url(self, target: dict) -> str:
        if target.get("url"):
            return target["url"]
        if not self.url_template:
            raise StreamUnavailable(
                LiveStatus.UNSUPPORTED,
                f"{self.platform}: sem modelo de URL. Cadastre o alvo com --url (link web do perfil/live).",
            )
        return self.url_template.format(handle=target["handle"].lstrip("@"))

    def auth_headers(self) -> dict:
        return dict(self.auth.get("headers") or {})

    def cookie_header(self, url: str) -> str | None:
        """Converte cookies.txt (Netscape) em header Cookie para o domínio da URL."""
        path = self.auth.get("cookies_file")
        if not path:
            return None
        host = (urlparse(url).hostname or "").removeprefix("www.")
        pairs = []
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("#HttpOnly_"):
                        line = line[len("#HttpOnly_"):]
                    elif not line or line.startswith("#"):
                        continue
                    f = line.split("\t")
                    if len(f) == 7 and host and host.endswith(f[0].lstrip(".").removeprefix("www.")):
                        pairs.append(f"{f[5]}={f[6]}")
        except OSError:
            return None
        return "; ".join(pairs) or None

    def missing_auth(self) -> CheckResult | None:
        if self.needs_auth and not self.auth.get("cookies_file") and not self.auth.get("headers"):
            return CheckResult(
                LiveStatus.AUTH_REQUIRED,
                detail=f"{self.platform} exige sessão. Exporte cookies.txt do navegador logado e rode: "
                       f"python main.py auth {self.platform} --cookies caminho\\cookies.txt",
            )
        return None

    # -- contrato -------------------------------------------------------
    def check_live(self, target: dict) -> CheckResult:
        raise NotImplementedError

    def resolve_stream(self, target: dict) -> StreamInfo:
        raise NotImplementedError
