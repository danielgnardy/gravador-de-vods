"""Controle das gravações: um processo por canal, lock contra duplicidade, reconexão e remux."""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from extractors.base import LiveStatus, StreamInfo, StreamUnavailable
from quota import GB, Quota, folder_size
from storage import ST_AUTH, ST_MONITOR, ST_NOSPACE, ST_RECORDING, Storage

log = logging.getLogger("recorder")
# Windows: evita abrir janela do CMD para o ffmpeg/streamlink
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def safe_name(s: str) -> str:
    return re.sub(r"[^\w.-]+", "_", s, flags=re.UNICODE).strip("_")[:80] or "canal"


class RecordingSession(threading.Thread):
    def __init__(self, recorder: "Recorder", target: dict, extractor):
        super().__init__(daemon=True, name=f"rec-{target['platform']}-{target['handle']}")
        self.rec = recorder
        self.s = recorder.settings
        self.db: Storage = recorder.storage
        self.target = target
        self.extractor = extractor
        self.stop_event = threading.Event()
        self.proc: subprocess.Popen | None = None

    # -- loop principal --------------------------------------------------
    def run(self) -> None:
        t = self.target
        base = f"{safe_name(t['platform'])}_{safe_name(t['handle'])}_{datetime.now():%Y-%m-%d_%H-%M-%S}"
        work = self.s.path("temp_dir") / base
        work.mkdir(parents=True, exist_ok=True)
        rec_id = self.db.start_recording(t["id"], str(work))
        self.db.set_state(t["id"], ST_RECORDING)
        parts: list[str] = []
        started = time.time()
        last_alive = time.time()
        final_state, err, title = ST_MONITOR, None, None
        self.no_space = False
        log.info("[%s/%s] gravação iniciada -> %s", t["platform"], t["handle"], work)
        try:
            while not self.stop_event.is_set():
                try:
                    info = self.extractor.resolve_stream(t)
                except StreamUnavailable as e:
                    if e.status == LiveStatus.AUTH_REQUIRED:
                        final_state, err = ST_AUTH, e.detail or "sessão expirada"
                        log.warning("[%s/%s] autenticação necessária: %s", t["platform"], t["handle"], err)
                        break
                    if time.time() - last_alive > self.s.reconnect_grace_s:
                        break
                    self.stop_event.wait(10)
                    continue
                except Exception as e:  # rede, parsing etc.
                    log.warning("[%s/%s] falha ao resolver stream: %s", t["platform"], t["handle"], e)
                    if time.time() - last_alive > self.s.reconnect_grace_s:
                        err = str(e)
                        break
                    self.stop_event.wait(10)
                    continue

                title = title or info.title
                part = work / f"part{len(parts) + 1:03d}.{self.s.raw_container}"
                rc = self._record_part(info, part, work)
                if part.exists() and part.stat().st_size > 0:
                    parts.append(str(part))
                    self.db.update_recording(rec_id, parts=parts, title=title)
                log.info("[%s/%s] parte %s finalizada (rc=%s)", t["platform"], t["handle"], part.name, rc)
                last_alive = time.time()
                if self.no_space:
                    final_state = ST_NOSPACE
                    err = f"Limite de {self.s.max_storage_gb:.0f} GB da pasta atingido (ou disco quase cheio)"
                    log.warning("[%s/%s] %s: gravação encerrada.", t["platform"], t["handle"], err)
                    break
                self.stop_event.wait(1)   # evita laço apertado se a live acabou mas o status ainda diz "ao vivo"
        finally:
            ended = time.time()
            status = "interrompida" if self.stop_event.is_set() else "concluida"
            self.db.update_recording(rec_id, ended_at=ended, duration_s=round(ended - started, 1),
                                     status=status if parts else "vazia", error=err)
            if parts:
                self.rec.finalize(rec_id, parts, work, t)
            else:
                shutil.rmtree(work, ignore_errors=True)
                self.db.update_recording(rec_id, convert_status="ok")
            if self.db.get_target(t["id"]):
                self.db.set_state(t["id"], final_state, err)
            self.rec._release(t["id"])
            log.info("[%s/%s] gravação encerrada (%s)", t["platform"], t["handle"], status)

    # -- um processo de captura -------------------------------------------
    def _record_part(self, info: StreamInfo, out: Path, work: Path) -> int | None:
        if info.tool == "streamlink":
            cmd = [sys.executable, "-m", "streamlink", "--loglevel", "warning",
                   "--retry-open", "3", "--force", "-o", str(out)]
            for k, v in info.headers.items():
                cmd += ["--http-header", f"{k}={v}"]
            cmd += [info.url, "best"]
        else:
            fmt = "matroska" if self.s.raw_container == "mkv" else "mpegts"
            headers = dict(info.headers)
            ua = headers.pop("User-Agent", self.s.user_agent)
            cmd = [self.rec.ffmpeg, "-hide_banner", "-loglevel", "warning", "-y"]
            if ".m3u8" in info.url.lower():
                # HLS: o demuxer já recarrega a playlist; -reconnect_streamed gera loop infinito
                # de "Will reconnect ... End of file" no fim da playlist.
                cmd += ["-rw_timeout", "30000000", "-live_start_index", "-3"]
            else:
                cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
                        "-reconnect_delay_max", "30", "-rw_timeout", "30000000"]
            cmd += ["-user_agent", ua]
            if headers:
                cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
            cmd += ["-i", info.url, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", fmt, str(out)]

        with open(work / "captura.log", "ab") as errlog:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errlog,
                                         creationflags=NO_WINDOW)
            last_q = time.time()
            while self.proc.poll() is None:
                if self.stop_event.wait(1):
                    self._graceful_stop(info.tool)
                    break
                if time.time() - last_q >= 30:   # checa a cota a cada 30 s
                    last_q = time.time()
                    # reserva o tamanho atual para o remux final caber no limite
                    if not self.rec.quota.has_room(reserve=folder_size(work)):
                        self.no_space = True
                        self._graceful_stop(info.tool)
                        break
            return self.proc.wait()

    def _graceful_stop(self, tool: str) -> None:
        p = self.proc
        if not p or p.poll() is not None:
            return
        try:
            if tool == "ffmpeg" and p.stdin:
                p.stdin.write(b"q")
                p.stdin.flush()
            else:
                p.terminate()
            p.wait(timeout=15)
        except Exception:
            p.kill()

    def stop(self) -> None:
        self.stop_event.set()


class Recorder:
    def __init__(self, settings, storage: Storage, ffmpeg: str):
        self.settings = settings
        self.storage = storage
        self.ffmpeg = ffmpeg
        self.quota = Quota(settings, storage)
        self._sessions: dict[int, RecordingSession] = {}
        self._lock = threading.Lock()   # lock por canal: no máximo 1 sessão por target_id

    def is_recording(self, target_id: int) -> bool:
        with self._lock:
            return target_id in self._sessions

    def active_ids(self) -> list[int]:
        with self._lock:
            return list(self._sessions)

    def start(self, target: dict, extractor) -> bool:
        with self._lock:
            if target["id"] in self._sessions:
                return False
            if not self.quota.has_room(reserve=1 * GB):
                if target.get("state") != ST_NOSPACE:
                    log.warning("Sem espaço para gravar %s/%s. %s", target["platform"], target["handle"],
                                self.quota.summary().replace("\n", " | "))
                    self.storage.set_state(target["id"], ST_NOSPACE,
                                           f"Limite de {self.settings.max_storage_gb:.0f} GB atingido")
                return False
            if len(self._sessions) >= self.settings.max_concurrent_recordings:
                log.warning("Limite de %s gravações simultâneas atingido; %s/%s aguardará.",
                            self.settings.max_concurrent_recordings, target["platform"], target["handle"])
                return False
            sess = RecordingSession(self, target, extractor)
            self._sessions[target["id"]] = sess
        sess.start()
        return True

    def stop(self, target_id: int) -> None:
        with self._lock:
            sess = self._sessions.get(target_id)
        if sess:
            sess.stop()

    def stop_all(self, timeout: float = 60) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            s.stop()
        deadline = time.time() + timeout
        for s in sessions:
            s.join(max(0.1, deadline - time.time()))

    def _release(self, target_id: int) -> None:
        with self._lock:
            self._sessions.pop(target_id, None)

    # -- remux -----------------------------------------------------------
    def finalize(self, rec_id: int, parts: list[str], work: Path, target: dict) -> bool:
        parts = [p for p in parts if Path(p).exists() and Path(p).stat().st_size > 0]
        if not parts:
            self.storage.update_recording(rec_id, convert_status="falhou", error="partes ausentes")
            return False
        out_dir = self.settings.path("output_dir") / safe_name(target["platform"]) / safe_name(target["handle"])
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{Path(work).name}.{self.settings.final_container}"

        if not self.quota.has_room(reserve=sum(Path(p).stat().st_size for p in parts)):
            msg = f"sem espaço para converter; arquivo bruto mantido em {work} (abre no VLC)"
            self.storage.update_recording(rec_id, convert_status="falhou", error=msg)
            log.error("Remux adiado: %s", msg)
            return False
        joined = None
        if len(parts) == 1:
            inputs = ["-i", parts[0]]
        elif all(p.lower().endswith(".ts") for p in parts):
            # MPEG-TS pode ser emendado byte a byte; evita os erros de timestamp do concat demuxer
            joined = Path(work) / "_junto.ts"
            with open(joined, "wb") as dst:
                for p in parts:
                    with open(p, "rb") as src:
                        shutil.copyfileobj(src, dst, 8 * 1024 * 1024)
            inputs = ["-fflags", "+genpts+igndts", "-i", str(joined)]
        else:
            lst = Path(work) / "concat.txt"
            lst.write_text("".join("file '{}'\n".format(Path(p).as_posix().replace("'", "'\\''")) for p in parts),
                           encoding="utf-8")
            inputs = ["-f", "concat", "-safe", "0", "-i", str(lst)]
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
               "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero"]
        if self.settings.final_container == "mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(out))

        r = subprocess.run(cmd, capture_output=True, text=True, errors="ignore", creationflags=NO_WINDOW)
        if joined is not None:
            joined.unlink(missing_ok=True)
        if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
            self.storage.update_recording(rec_id, final_path=str(out), size_bytes=out.stat().st_size,
                                          convert_status="ok")
            if self.settings.delete_raw_after_remux:
                shutil.rmtree(work, ignore_errors=True)
            log.info("Remux OK: %s", out)
            return True
        self.storage.update_recording(rec_id, convert_status="falhou", error=(r.stderr or "")[-500:])
        log.error("Remux falhou (rc=%s, brutos mantidos em %s): %s", r.returncode, work, (r.stderr or "")[-300:])
        return False

    def recover_unfinished(self) -> None:
        """Ao iniciar: finaliza gravações que ficaram abertas por queda de energia/fechamento."""
        import json
        for rec in self.storage.unfinished_recordings():
            parts = json.loads(rec.get("parts_json") or "[]")
            work = Path(rec["work_dir"] or "")
            if rec["status"] == "gravando":
                self.storage.update_recording(rec["id"], status="interrompida" if parts else "vazia",
                                              ended_at=rec["ended_at"] or time.time())
            if parts and work.exists():
                log.info("Recuperando gravação #%s (%s parte(s))", rec["id"], len(parts))
                self.finalize(rec["id"], parts, work,
                              {"platform": rec.get("platform") or "desconhecido",
                               "handle": rec.get("handle") or str(rec["target_id"])})
            elif not parts:
                self.storage.update_recording(rec["id"], convert_status="ok")
