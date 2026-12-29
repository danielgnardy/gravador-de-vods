"""Configuração central. Valores podem ser sobrescritos em config.json (gerado no 1º uso)."""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"


@dataclass
class Settings:
    # Monitoramento
    check_interval_s: int = 60          # intervalo base entre checagens do mesmo perfil
    jitter_s: int = 20                  # aleatório somado ao intervalo (0..jitter)
    platform_min_gap_s: float = 3.0     # espaço mínimo entre requisições à mesma plataforma
    check_workers: int = 4              # checagens em paralelo
    error_backoff_max_s: int = 900      # teto do backoff exponencial em erro
    auth_recheck_s: int = 1800          # rechecagem quando falta login/cookie ou plataforma sem adaptador

    # Gravação
    max_concurrent_recordings: int = 4
    reconnect_grace_s: int = 120        # tempo tolerado offline antes de encerrar a gravação
    raw_container: str = "ts"           # ts | mkv (gravação bruta resistente a quedas)
    final_container: str = "mp4"        # remux final com -c copy
    delete_raw_after_remux: bool = True

    # Armazenamento das lives (pasta separada; pode ser absoluta, ex.: "D:/Lives Gravadas")
    output_dir: str = "Lives Gravadas"
    temp_dir: str = "Lives Gravadas/_gravando"     # brutos em andamento (contam na cota)
    max_storage_gb: float = 20.0                   # limite total da pasta
    quota_action: str = "apagar_antigas"           # apagar_antigas = apaga as mais velhas | parar = não grava mais
    min_free_disk_gb: float = 2.0                  # nunca deixa o disco com menos que isso livre

    # Outros caminhos (relativos à pasta do programa ou absolutos)
    log_dir: str = "logs"
    db_path: str = "data/gravador.db"
    ffmpeg_path: str = "ffmpeg"         # nome no PATH ou caminho completo do ffmpeg.exe

    config_version: int = 2

    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    )

    def path(self, attr: str) -> Path:
        p = Path(getattr(self, attr))
        return p if p.is_absolute() else BASE_DIR / p

    def ensure_dirs(self) -> None:
        for attr in ("output_dir", "temp_dir", "log_dir"):
            self.path(attr).mkdir(parents=True, exist_ok=True)
        self.path("db_path").parent.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    s = Settings()
    if CONFIG_FILE.exists():
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        # migração: pastas padrão antigas -> "Lives Gravadas"
        if data.get("output_dir") == "gravacoes":
            data.pop("output_dir")
        if data.get("temp_dir") == "gravacoes/_parciais":
            data.pop("temp_dir")
        if data.get("config_version", 1) < 2:   # v2: padrão passou a ser apagar as antigas
            data["quota_action"] = "apagar_antigas"
            data["config_version"] = 2
        for k, v in data.items():
            if hasattr(s, k):
                setattr(s, k, v)
    # regrava com chaves novas incluídas
    CONFIG_FILE.write_text(json.dumps(asdict(s), indent=2, ensure_ascii=False), encoding="utf-8")
    s.ensure_dirs()
    return s


def find_ffmpeg(s: Settings) -> str | None:
    p = s.ffmpeg_path
    if os.path.isfile(p):
        return p
    return shutil.which(p)
