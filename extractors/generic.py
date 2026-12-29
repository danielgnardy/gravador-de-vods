"""Adaptadores genéricos: yt-dlp (resolve URL direta para o ffmpeg) e Streamlink."""
from __future__ import annotations

from .base import (BaseExtractor, CheckResult, LiveStatus, StreamInfo,
                   StreamUnavailable, classify_error)


class YtDlpExtractor(BaseExtractor):
    """Usa yt-dlp apenas para descobrir se está ao vivo e obter a URL HLS/FLV; o ffmpeg grava."""

    ytdlp_format = "best"   # formato único (áudio+vídeo juntos) para o ffmpeg gravar com -c copy

    def _opts(self) -> dict:
        opts = {
            "quiet": True, "no_warnings": True, "skip_download": True,
            "noplaylist": True, "socket_timeout": 20, "format": self.ytdlp_format,
            "http_headers": {"User-Agent": self.settings.user_agent, **self.auth_headers()},
        }
        if self.auth.get("cookies_file"):
            opts["cookiefile"] = self.auth["cookies_file"]
        return opts

    def _probe(self, target: dict) -> tuple[LiveStatus, dict | None, str | None]:
        miss = self.missing_auth()
        if miss:
            return miss.status, None, miss.detail
        import yt_dlp

        url = self.channel_url(target)
        try:
            with yt_dlp.YoutubeDL(self._opts()) as ydl:
                info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            msg = str(e)
            return classify_error(msg), None, msg[-300:]
        if info and info.get("_type") == "playlist":
            info = next((e for e in info.get("entries") or [] if e and e.get("is_live")), None)
        if not info:
            return LiveStatus.OFFLINE, None, None
        live = info.get("is_live") or info.get("live_status") == "is_live"
        return (LiveStatus.ONLINE if live else LiveStatus.OFFLINE), info, None

    def check_live(self, target: dict) -> CheckResult:
        status, info, detail = self._probe(target)
        return CheckResult(status, title=(info or {}).get("title"), detail=detail)

    def resolve_stream(self, target: dict) -> StreamInfo:
        status, info, detail = self._probe(target)
        if status != LiveStatus.ONLINE or not info:
            raise StreamUnavailable(status, detail or "")
        url = info.get("url")
        if not url:
            raise StreamUnavailable(LiveStatus.ERROR, "yt-dlp não retornou URL única; ajuste ytdlp_format")
        return StreamInfo(url=url, tool="ffmpeg", headers=info.get("http_headers") or {}, title=info.get("title"))


class StreamlinkExtractor(BaseExtractor):
    """Checa via API do Streamlink e grava com o CLI do Streamlink (lida com HLS, anúncios, tokens)."""

    def _headers(self, url: str) -> dict:
        h = {"User-Agent": self.settings.user_agent, **self.auth_headers()}
        ck = self.cookie_header(url)
        if ck:
            h["Cookie"] = ck
        return h

    def _streams(self, target: dict):
        miss = self.missing_auth()
        if miss:
            raise StreamUnavailable(miss.status, miss.detail or "")
        from streamlink import Streamlink
        from streamlink.exceptions import NoPluginError, PluginError

        url = self.channel_url(target)
        session = Streamlink()
        session.set_option("http-headers", self._headers(url))
        try:
            return url, session.streams(url)
        except NoPluginError:
            raise StreamUnavailable(LiveStatus.UNSUPPORTED, f"Streamlink sem plugin para {url}")
        except PluginError as e:
            raise StreamUnavailable(classify_error(str(e)), str(e)[-300:])

    def check_live(self, target: dict) -> CheckResult:
        try:
            _, streams = self._streams(target)
        except StreamUnavailable as e:
            return CheckResult(e.status, detail=e.detail)
        return CheckResult(LiveStatus.ONLINE if streams else LiveStatus.OFFLINE)

    def resolve_stream(self, target: dict) -> StreamInfo:
        url, streams = self._streams(target)
        if not streams:
            raise StreamUnavailable(LiveStatus.OFFLINE)
        return StreamInfo(url=url, tool="streamlink", headers=self._headers(url))
