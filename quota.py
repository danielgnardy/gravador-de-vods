"""Controle de espaço da pasta "Lives Gravadas": limite total (padrão 20 GB) e mínimo livre no disco."""
from __future__ import annotations

import logging
import os
import shutil
import threading
from pathlib import Path

log = logging.getLogger("quota")
GB = 1024 ** 3


def folder_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class Quota:
    def __init__(self, settings, storage):
        self.s = settings
        self.db = storage
        self.root = settings.path("output_dir")
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @property
    def limit(self) -> int:
        return int(self.s.max_storage_gb * GB)

    def used(self) -> int:
        return folder_size(self.root)

    def free_disk(self) -> int:
        return shutil.disk_usage(self.root).free

    def stats(self) -> dict:
        u = self.used()
        return {"used": u, "limit": self.limit, "free_disk": self.free_disk(),
                "action": self.s.quota_action, "folder": str(self.root)}

    def summary(self) -> str:
        u, f = self.used(), self.free_disk()
        return (f"Pasta: {self.root}\nUso: {u / GB:.2f} GB de {self.s.max_storage_gb:.0f} GB "
                f"({u / self.limit * 100 if self.limit else 0:.0f}%)  |  Livre no disco: {f / GB:.1f} GB  |  "
                f"Ao encher: {self.s.quota_action}")

    def _disk_ok(self, extra: int = 0) -> bool:
        return self.free_disk() - extra > self.s.min_free_disk_gb * GB

    def has_room(self, reserve: int = 0) -> bool:
        """reserve = bytes a garantir além do uso atual (ex.: espaço do remux)."""
        with self._lock:
            if self.used() + reserve < self.limit and self._disk_ok(reserve):
                return True
            if self.s.quota_action == "apagar_antigas":
                self._delete_oldest(reserve)
                return self.used() + reserve < self.limit and self._disk_ok(reserve)
            return False

    def _delete_oldest(self, reserve: int) -> None:
        target = int(self.limit * 0.9) - reserve      # libera até 90% do limite
        for rec in self.db.oldest_finished():
            if self.used() <= target and self._disk_ok(reserve):
                break
            p = Path(rec["final_path"])
            try:
                size = p.stat().st_size
                p.unlink()
                self.db.update_recording(rec["id"], status="apagada_cota", final_path=None)
                log.warning("Cota: apagada gravação antiga %s (%.2f GB)", p.name, size / GB)
            except OSError as e:
                log.error("Cota: não consegui apagar %s: %s", p, e)
