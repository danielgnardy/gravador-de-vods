"""Imagens do painel: miniatura (frame da própria gravação) e foto do perfil (avatar da plataforma).

Tudo roda numa thread de fundo e fica em cache em data/thumbs e data/avatars.
"""
from __future__ import annotations

import html
import json
import logging
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("media")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LIVE_THUMB_EVERY_S = 60        # gravação ao vivo: atualiza a miniatura a cada minuto
AVATAR_MAX_AGE_S = 24 * 3600   # foto do perfil: rebusca 1x por dia
AVATAR_RETRY_S = 3600          # se falhar, tenta de novo em 1 h


class Media:
    def __init__(self, settings, ffmpeg: str, auth_lookup=None):
        self.s = settings
        self.ffmpeg = ffmpeg
        self.auth_lookup = auth_lookup   # db.get_auth: cookies salvos por plataforma
        base = settings.path("db_path").parent
        self.thumb_dir = base / "thumbs"
        self.avatar_dir = base / "avatars"
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
        self.avatar_dir.mkdir(parents=True, exist_ok=True)
        self._q: queue.Queue = queue.Queue()
        self._pending: set = set()
        self._tried: dict = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="media").start()

    # ------------------------------------------------------------ público
    def thumb_path(self, rec_id: int) -> Path:
        return self.thumb_dir / f"{rec_id}.jpg"

    def avatar_path(self, target_id: int) -> Path:
        return self.avatar_dir / f"{target_id}.jpg"

    def thumb_version(self, rec: dict) -> int | None:
        """Versão (mtime) da miniatura em cache; agenda geração/atualização quando preciso."""
        p = self.thumb_path(rec["id"])
        mt = p.stat().st_mtime if p.exists() else None
        live = rec.get("status") == "gravando"
        if mt is None or (live and time.time() - mt > LIVE_THUMB_EVERY_S):
            self._enqueue(("thumb", rec["id"]), rec)
        return int(mt) if mt else None

    def avatar_version(self, target: dict) -> int | None:
        p = self.avatar_path(target["id"])
        mt = p.stat().st_mtime if p.exists() else None
        if mt is None or time.time() - mt > AVATAR_MAX_AGE_S:
            self._enqueue(("avatar", target["id"]), target, retry_s=AVATAR_RETRY_S)
        return int(mt) if mt else None

    # ------------------------------------------------------------ fila
    def _enqueue(self, key, payload, retry_s: float = 20) -> None:
        with self._lock:
            if key in self._pending or time.time() - self._tried.get(key, 0) < retry_s:
                return
            self._pending.add(key)
            self._tried[key] = time.time()
        self._q.put((key, dict(payload)))

    def _worker(self) -> None:
        while True:
            key, payload = self._q.get()
            try:
                if key[0] == "thumb":
                    self._make_thumb(payload)
                else:
                    self._fetch_avatar(payload)
            except Exception as e:
                log.info("media %s falhou: %s", key, str(e)[:200])
            finally:
                with self._lock:
                    self._pending.discard(key)

    # ------------------------------------------------------------ miniatura
    def _source(self, rec: dict) -> tuple[Path | None, bool]:
        fp = rec.get("final_path")
        if fp and Path(fp).exists():
            return Path(fp), False
        wd = rec.get("work_dir")
        if wd and Path(wd).is_dir():
            parts = sorted(p for p in Path(wd).iterdir()
                           if p.suffix.lower() in (".ts", ".mkv") and not p.name.startswith("_") and p.stat().st_size > 0)
            if parts:
                return parts[-1], True
        return None, False

    def _make_thumb(self, rec: dict) -> None:
        src, raw = self._source(rec)
        if not src:
            return
        out = self.thumb_path(rec["id"])
        tmp = out.with_suffix(".tmp.jpg")
        vf = ["-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(tmp)]
        if raw:   # parte ainda gravando (ou bruta): pega um frame perto do fim
            attempts = [["-sseof", "-4", "-i", str(src)], ["-i", str(src)]]
        else:
            dur = float(rec.get("duration_s") or 0)
            at = max(1.0, min(30.0, dur * 0.2)) if dur else 5.0
            attempts = [["-ss", f"{at:.1f}", "-i", str(src)], ["-i", str(src)]]
        for inp in attempts:
            cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inp, *vf]
            try:
                subprocess.run(cmd, capture_output=True, timeout=25, creationflags=NO_WINDOW)
            except subprocess.TimeoutExpired:
                continue
            if tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(out)
                return
        tmp.unlink(missing_ok=True)

    # ------------------------------------------------------------ avatar
    def _cookie_header(self, platform: str | None, url: str) -> str | None:
        if not (platform and self.auth_lookup):
            return None
        try:
            from http.cookiejar import MozillaCookieJar
            from urllib.parse import urlparse
            f = (self.auth_lookup(platform) or {}).get("cookies_file")
            if not f:
                return None
            jar = MozillaCookieJar()
            jar.load(f, ignore_discard=True, ignore_expires=True)
            host = urlparse(url).hostname or ""
            pairs = [f"{c.name}={c.value}" for c in jar if host.endswith(c.domain.lstrip("."))]
            return "; ".join(pairs) or None
        except Exception:
            return None

    def _open(self, ydl, url: str, headers: dict | None = None, platform: str | None = None) -> bytes:
        from yt_dlp.networking import Request
        hdrs = {"User-Agent": self.s.user_agent, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8", **(headers or {})}
        ck = self._cookie_header(platform, url)
        if ck:
            hdrs["Cookie"] = ck
        ext = {}
        try:   # usa impersonation do curl_cffi se estiver instalado (ajuda com Cloudflare)
            from yt_dlp.networking.impersonate import ImpersonateTarget
            target = ImpersonateTarget("chrome")
            if ydl._impersonate_target_available(target):
                ext["impersonate"] = target
        except Exception:
            pass
        with ydl.urlopen(Request(url, headers=hdrs, extensions=ext)) as r:
            return r.read()

    @staticmethod
    def _og_image(page: str) -> str | None:
        for pat in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']'):
            m = re.search(pat, page, re.I)
            if m:
                return html.unescape(m.group(1))
        return None

    def _avatar_url(self, ydl, t: dict) -> str | None:
        plat, handle = t["platform"], t["handle"].lstrip("@")
        url = t.get("url") or ""
        if plat == "kick":
            slug = re.sub(r"^https?://(www\.)?kick\.com/", "", url).split("/")[0] if "kick.com/" in url else handle
            data = json.loads(self._open(ydl, f"https://kick.com/api/v2/channels/{slug}",
                                         {"Accept": "application/json"}))
            return (data.get("user") or {}).get("profile_pic")
        if plat == "youtube":
            if "watch" in url or "/live/" in url or "youtu.be" in url:
                info = ydl.extract_info(url, download=False, process=False)
                page_url = (info or {}).get("channel_url") or (info or {}).get("uploader_url")
            else:
                page_url = url or f"https://www.youtube.com/@{handle}"
            if not page_url:
                return None
            return self._og_image(self._open(ydl, page_url).decode("utf-8", "ignore"))
        templates = {"twitch": "https://www.twitch.tv/{h}"}
        page_url = url or (templates.get(plat) or "").format(h=handle)
        if not page_url:
            return None
        return self._og_image(self._open(ydl, page_url, platform=plat).decode("utf-8", "ignore"))

    def _fetch_avatar(self, t: dict) -> None:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "socket_timeout": 15}) as ydl:
            img_url = self._avatar_url(ydl, t)
            if not img_url:
                return
            if img_url.startswith("//"):
                img_url = "https:" + img_url
            data = self._open(ydl, img_url)
        if len(data) < 500:
            return
        out = self.avatar_path(t["id"])
        raw = out.with_suffix(".src")
        raw.write_bytes(data)
        # normaliza para JPG quadrado 160px (aceita webp/png/jpg)
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw),
               "-vf", "scale=160:160:force_original_aspect_ratio=increase,crop=160:160", "-q:v", "3", str(out)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=20, creationflags=NO_WINDOW)
        finally:
            raw.unlink(missing_ok=True)
        if out.exists():
            log.info("[%s/%s] foto do perfil atualizada", t["platform"], t["handle"])
