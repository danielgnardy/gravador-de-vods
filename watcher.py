"""Agendador: checa alvos ativos com intervalo + jitter, espaçamento por plataforma e backoff."""
from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from extractors import get_extractor
from extractors.base import CheckResult, LiveStatus, StreamUnavailable
from storage import ST_AUTH, ST_ERROR, ST_MONITOR, ST_NOSPACE, ST_UNSUPPORTED, Storage

log = logging.getLogger("watcher")


class Watcher:
    def __init__(self, settings, storage: Storage, recorder):
        self.s = settings
        self.db = storage
        self.recorder = recorder
        self._next: dict[int, float] = {}
        self._fails: dict[int, int] = {}
        self._platform_last: dict[str, float] = {}
        self._inflight: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=self.s.check_workers, thread_name_prefix="check")

    def check_now(self, tid: int) -> None:
        with self._lock:
            self._next.pop(tid, None)
            self._fails.pop(tid, None)

    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        log.info("Monitor iniciado (intervalo %ss + jitter até %ss).", self.s.check_interval_s, self.s.jitter_s)
        while not self._stop.is_set():
            targets = self.db.list_targets()
            active_ids = {t["id"] for t in targets if t["active"]}

            # pausado/removido durante gravação => encerra a gravação
            for tid in self.recorder.active_ids():
                if tid not in active_ids:
                    log.info("Alvo #%s pausado/removido: encerrando gravação.", tid)
                    self.recorder.stop(tid)

            now = time.time()
            for t in targets:
                tid = t["id"]
                if not t["active"] or self.recorder.is_recording(tid):
                    continue
                if t["state"] == ST_AUTH and \
                        (self.db.get_auth(t["platform"]).get("updated_at") or 0) > (t["last_check"] or 0):
                    self._next.pop(tid, None)   # cookies renovados => recheca já
                with self._lock:
                    if tid in self._inflight or self._next.get(tid, 0) > now:
                        continue
                    if now - self._platform_last.get(t["platform"], 0) < self.s.platform_min_gap_s:
                        continue
                    self._platform_last[t["platform"]] = now
                    self._inflight.add(tid)
                self._pool.submit(self._check, t)
            self._stop.wait(1.0)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _schedule(self, tid: int, base: float) -> None:
        with self._lock:
            self._next[tid] = time.time() + base + random.uniform(0, self.s.jitter_s)

    def _backoff(self, t: dict, detail: str) -> None:
        tid = t["id"]
        n = self._fails.get(tid, 0) + 1
        self._fails[tid] = n
        delay = min(self.s.check_interval_s * (2 ** n), self.s.error_backoff_max_s)
        self.db.set_state(tid, ST_ERROR, detail[-300:])
        log.warning("[%s/%s] erro (%sª vez), nova tentativa em ~%ss: %s",
                    t["platform"], t["handle"], n, int(delay), detail[-200:])
        self._schedule(tid, delay)

    def _check(self, t: dict) -> None:
        tid = t["id"]
        try:
            ex = get_extractor(t["platform"], self.s, self.db.get_auth(t["platform"]))
            try:
                res = ex.check_live(t)
            except StreamUnavailable as e:
                res = CheckResult(e.status, detail=e.detail)
            self.db.touch_check(tid)
            name = getattr(ex, "display_name", None)
            if name and not t.get("label"):      # cadastrado só com o ID: mostra o nome do perfil
                self.db.set_label_if_empty(tid, name)

            if res.status == LiveStatus.ONLINE:
                self._fails.pop(tid, None)
                if self.recorder.start(t, ex):
                    log.info("[%s/%s] AO VIVO: %s", t["platform"], t["handle"], res.title or "")
                self._schedule(tid, self.s.check_interval_s)
            elif res.status == LiveStatus.OFFLINE:
                self._fails.pop(tid, None)
                if t["state"] != ST_MONITOR and not (t["state"] == ST_NOSPACE
                                                     and not self.recorder.quota.has_room(1024 ** 3)):
                    self.db.set_state(tid, ST_MONITOR)
                self._schedule(tid, self.s.check_interval_s)
            elif res.status == LiveStatus.AUTH_REQUIRED:
                self.db.set_state(tid, ST_AUTH, res.detail)
                log.warning("[%s/%s] AUTENTICAÇÃO NECESSÁRIA: %s", t["platform"], t["handle"], res.detail)
                self._schedule(tid, self.s.auth_recheck_s)
            elif res.status == LiveStatus.UNSUPPORTED:
                if t["state"] != ST_UNSUPPORTED:
                    log.warning("[%s/%s] NÃO SUPORTADO: %s", t["platform"], t["handle"], res.detail)
                self.db.set_state(tid, ST_UNSUPPORTED, res.detail)
                self._schedule(tid, self.s.auth_recheck_s)
            else:
                self._backoff(t, res.detail or "erro desconhecido")
        except Exception as e:
            self._backoff(t, f"{type(e).__name__}: {e}")
        finally:
            with self._lock:
                self._inflight.discard(tid)
