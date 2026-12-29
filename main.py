"""Ponto de entrada: menu interativo (sem argumentos) ou CLI.

  python main.py                      -> painel web (monitor + interface no navegador)
  python main.py menu                 -> menu no terminal
  python main.py run                  -> inicia o monitor
  python main.py add twitch nome [--url URL] [--label TXT]
  python main.py list | space | history [--limit N]
  python main.py pause ID | resume ID | remove ID
  python main.py auth youtube --cookies cookies.txt [--header "Nome: valor"]
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sqlite3
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler

from config import find_ffmpeg, load_settings
from extractors import PLATFORMS
from storage import Storage

log = logging.getLogger("main")


def setup_logging(settings) -> None:
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(settings.path("log_dir") / "app.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.handlers[:] = [fh]
    if sys.stdout:  # pythonw (painel sem janela) não tem console
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(fmt)
        root.handlers.append(ch)


def alert(msg: str) -> None:
    """Mostra o erro mesmo sem console (modo painel via pythonw)."""
    print(msg)
    log.error(msg)
    if not sys.stdout and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, "Gravador de VODs", 0x10)


class SingleInstance:
    """Impede duas instâncias do monitor gravando o mesmo canal em paralelo."""

    def __init__(self, path):
        self.fh = open(path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("[ERRO] O monitor já está rodando em outra janela.")


# ----------------------------------------------------------------- comandos
def cmd_run(settings, db: Storage, web: bool = False) -> int:
    ffmpeg = find_ffmpeg(settings)
    if not ffmpeg:
        alert("FFmpeg não encontrado. Instale (winget install Gyan.FFmpeg) ou informe o caminho "
              "completo em config.json -> ffmpeg_path.")
        return 2
    try:
        _lock = SingleInstance(settings.path("db_path").with_suffix(".lock"))  # noqa: F841 (mantém o lock vivo)
    except SystemExit:
        if web:  # já está rodando: só abre o painel
            from painel import open_panel_window
            open_panel_window()
            return 0
        raise

    from recorder import Recorder
    from watcher import Watcher

    db.reset_recording_states()
    recorder = Recorder(settings, db, ffmpeg)
    recorder.recover_unfinished()
    watcher = Watcher(settings, db, recorder)

    def shutdown(*_):
        log.info("Encerrando: finalizando gravações em andamento...")
        watcher.stop()

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, shutdown)
    log.info(recorder.quota.summary().replace("\n", " | "))
    if not db.list_targets(active_only=True):
        log.warning("Nenhum alvo ativo. Adicione com: python main.py add <plataforma> <perfil>")
    try:
        if web:
            import threading
            from painel import serve
            threading.Thread(target=watcher.run_forever, daemon=True, name="watcher").start()
            serve(settings, db, recorder, watcher)   # bloqueia até "Encerrar" no painel
        else:
            watcher.run_forever()
    finally:
        watcher.stop()
        recorder.stop_all(timeout=60)
    log.info("Monitor encerrado.")
    return 0


def cmd_add(db, platform, handle, url=None, label=None) -> int:
    platform = platform.lower()
    if platform not in PLATFORMS:
        print(f"Plataforma inválida. Opções: {', '.join(PLATFORMS)}")
        return 1
    try:
        tid = db.add_target(platform, handle, url or None, label or None)
    except sqlite3.IntegrityError:
        print("Esse perfil já está cadastrado.")
        return 1
    print(f"Alvo #{tid} adicionado: {platform}/{handle}")
    return 0


def fmt_ts(ts) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m %H:%M") if ts else "-"


def cmd_list(db) -> int:
    rows = db.list_targets()
    if not rows:
        print("Nenhum alvo cadastrado.")
        return 0
    print(f"{'ID':>3}  {'PLATAFORMA':<10} {'PERFIL':<24} {'ATIVO':<5} {'ESTADO':<16} {'ÚLT.CHECK':<11} ERRO")
    for t in rows:
        print(f"{t['id']:>3}  {t['platform']:<10} {t['handle'][:24]:<24} {'sim' if t['active'] else 'não':<5} "
              f"{t['state']:<16} {fmt_ts(t['last_check']):<11} {(t['last_error'] or '')[:60]}")
    return 0


def cmd_history(db, limit=30) -> int:
    rows = db.list_recordings(limit)
    if not rows:
        print("Sem gravações.")
        return 0
    for r in rows:
        dur = f"{int(r['duration_s'] or 0) // 60}min"
        size = f"{(r['size_bytes'] or 0) / 1_048_576:.0f}MB"
        print(f"#{r['id']:<4} {fmt_ts(r['started_at'])}  {r['platform']}/{r['handle']}  {dur:>7} {size:>7}  "
              f"{r['status']}/{r['convert_status']}  {r['final_path'] or r['work_dir'] or ''}")
    return 0


def cmd_space(settings, db) -> int:
    from quota import Quota
    print(Quota(settings, db).summary())
    return 0


def cmd_auth(db, platform, cookies=None, headers=None) -> int:
    hdrs = {}
    for h in headers or []:
        k, _, v = h.partition(":")
        if k and v:
            hdrs[k.strip()] = v.strip()
    if cookies and not os.path.isfile(cookies):
        print("Arquivo de cookies não encontrado.")
        return 1
    db.set_auth(platform, os.path.abspath(cookies) if cookies else None, hdrs)
    print(f"Autenticação de {platform} atualizada. Alvos em 'auth_necessaria' serão rechecados em seguida.")
    return 0


# ----------------------------------------------------------------- menu
def menu(settings, db) -> int:
    while True:
        print("\n=== Gravador de VODs ===\n1) Iniciar monitor\n2) Listar alvos\n3) Adicionar alvo\n"
              "4) Pausar/retomar alvo\n5) Remover alvo\n6) Histórico\n7) Cookies/headers de plataforma\n"
              "8) Espaço usado / abrir pasta das lives\n0) Sair")
        op = input("> ").strip()
        try:
            if op == "1":
                return cmd_run(settings, db)
            elif op == "2":
                cmd_list(db)
            elif op == "3":
                print("Plataformas:", ", ".join(PLATFORMS))
                cmd_add(db, input("Plataforma: ").strip(), input("Perfil/ID: ").strip(),
                        input("URL (opcional): ").strip(), input("Rótulo (opcional): ").strip())
            elif op == "4":
                cmd_list(db)
                t = db.get_target(int(input("ID: ")))
                if t:
                    db.set_active(t["id"], not t["active"])
                    print("Retomado." if not t["active"] else "Pausado.")
            elif op == "5":
                cmd_list(db)
                db.remove_target(int(input("ID para remover: ")))
                print("Removido.")
            elif op == "6":
                cmd_history(db)
            elif op == "7":
                p = input("Plataforma: ").strip()
                c = input("Caminho do cookies.txt (vazio = nenhum): ").strip().strip('"') or None
                h = input("Header extra 'Nome: valor' (vazio = nenhum): ").strip()
                cmd_auth(db, p, c, [h] if h else None)
            elif op == "8":
                cmd_space(settings, db)
                if os.name == "nt":
                    os.startfile(settings.path("output_dir"))
            elif op == "0":
                return 0
        except (ValueError, KeyboardInterrupt):
            print("Entrada inválida.")


def main(argv=None) -> int:
    settings = load_settings()
    setup_logging(settings)
    db = Storage(settings.path("db_path"))

    ap = argparse.ArgumentParser(prog="main.py")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("run")
    sub.add_parser("web")
    sub.add_parser("menu")
    a = sub.add_parser("add"); a.add_argument("platform"); a.add_argument("handle")
    a.add_argument("--url"); a.add_argument("--label")
    sub.add_parser("list")
    sub.add_parser("space")
    h = sub.add_parser("history"); h.add_argument("--limit", type=int, default=30)
    for name in ("pause", "resume", "remove"):
        sub.add_parser(name).add_argument("id", type=int)
    au = sub.add_parser("auth"); au.add_argument("platform"); au.add_argument("--cookies")
    au.add_argument("--header", action="append")
    args = ap.parse_args(argv)

    if args.cmd in (None, "web"):
        return cmd_run(settings, db, web=True)
    if args.cmd == "menu":
        return menu(settings, db)
    if args.cmd == "run":
        return cmd_run(settings, db)
    if args.cmd == "add":
        return cmd_add(db, args.platform, args.handle, args.url, args.label)
    if args.cmd == "list":
        return cmd_list(db)
    if args.cmd == "space":
        return cmd_space(settings, db)
    if args.cmd == "history":
        return cmd_history(db, args.limit)
    if args.cmd in ("pause", "resume"):
        db.set_active(args.id, args.cmd == "resume")
        return cmd_list(db)
    if args.cmd == "remove":
        db.remove_target(args.id)
        return cmd_list(db)
    if args.cmd == "auth":
        return cmd_auth(db, args.platform, args.cookies, args.header)
    return 1


if __name__ == "__main__":
    sys.exit(main())
