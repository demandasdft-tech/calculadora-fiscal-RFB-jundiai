import os
import sys
import time
import signal
import argparse
import threading
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):
    ROOT_FOR_IMPORT = str(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)))
else:
    ROOT_FOR_IMPORT = str(Path(__file__).resolve().parent.parent)

if ROOT_FOR_IMPORT not in sys.path:
    sys.path.insert(0, ROOT_FOR_IMPORT)

if getattr(sys, "frozen", False) and (sys.stdout is None or sys.stderr is None):
    log_dir = Path(sys.executable).resolve().parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    _gui_log = open(log_dir / "app-gui.log", "a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _gui_log
    if sys.stderr is None:
        sys.stderr = _gui_log

import uvicorn
import httpx

from app.server import app, manager, register_shutdown_hook


def is_hub_already_running(port: int) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/api/status", timeout=1.2)
        return r.status_code == 200
    except Exception:
        return False


def wait_for_fastapi_and_open_browser(app_url: str, open_browser: bool):
    if not open_browser:
        return
    for _ in range(40):
        try:
            r = httpx.get(f"{app_url}/api/status", timeout=1.0)
            if r.status_code == 200:
                webbrowser.open(app_url)
                return
        except Exception:
            time.sleep(0.25)


def run_headless(host: str, port: int, open_browser: bool):
    app_url = f"http://127.0.0.1:{port}"
    print("====================================================")
    print(" Calculadora Fiscal RFB - Jundiaí (Hub Local)       ")
    print("====================================================")
    print(f"Bind: http://{host}:{port} | Acesso Local: {app_url}")
    print("Iniciando motores da Receita Federal...")

    config = uvicorn.Config(app, host=host, port=port, log_level="warning", log_config=None)
    server = uvicorn.Server(config)

    def _shutdown():
        server.should_exit = True

    register_shutdown_hook(_shutdown)
    threading.Thread(target=server.run, daemon=True).start()
    manager.start_all()

    if open_browser:
        threading.Thread(
            target=wait_for_fastapi_and_open_browser,
            args=(app_url, True),
            daemon=True,
        ).start()

    def handle_sig(signum, frame):
        print("\nEncerrando motores da RFB...")
        manager.stop_all()
        server.should_exit = True
        os._exit(0)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    print("Pronto! Pressione Ctrl+C ou chame POST /api/shutdown para encerrar.")
    while not server.should_exit:
        time.sleep(0.5)
    manager.stop_all()
    os._exit(0)


def run_desktop_gui(host: str, port: int, open_browser: bool):
    try:
        import tkinter as tk
        from tkinter import ttk
    except ImportError:
        run_headless(host, port, open_browser=True)
        return

    app_url = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", log_config=None)
    server = uvicorn.Server(config)

    root = tk.Tk()
    root.title("Calculadora Fiscal RFB - Jundiaí")
    root.geometry("480x330")
    root.resizable(False, False)

    def shutdown_from_any():
        try:
            root.after(0, _tk_shutdown)
        except Exception:
            manager.stop_all()
            os._exit(0)

    def _tk_shutdown():
        for k in status_vars:
            status_vars[k].set("Encerrando processos...")
        root.update_idletasks()
        manager.stop_all()
        server.should_exit = True
        root.destroy()
        os._exit(0)

    register_shutdown_hook(shutdown_from_any)
    threading.Thread(target=server.run, daemon=True).start()
    threading.Thread(target=manager.start_all, daemon=True).start()
    threading.Thread(
        target=wait_for_fastapi_and_open_browser,
        args=(app_url, open_browser),
        daemon=True,
    ).start()

    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="Calculadora Fiscal Offline (RFB) — Hub Local", font=("Segoe UI", 12, "bold")).pack(anchor="w")
    ttk.Label(frame, text=f"Hub REST ativo em {app_url}. Mantenha esta janela aberta.", font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 12))

    status_vars = {
        "regime_regular": tk.StringVar(value="Regime Regular (18081): Iniciando..."),
        "simples_nacional": tk.StringVar(value="Simples Nacional (18082): Iniciando..."),
        "danfse": tk.StringVar(value="Gerador DANFSe (18083): Iniciando..."),
    }
    for var in status_vars.values():
        ttk.Label(frame, textvariable=var, font=("Segoe UI", 9)).pack(anchor="w", pady=2)

    btn_frame = ttk.Frame(frame)
    btn_frame.pack(fill="x", pady=(16, 6))
    ttk.Button(btn_frame, text="Abrir Interface no Navegador", command=lambda: webbrowser.open(app_url)).pack(fill="x", pady=4)

    sw_frame = ttk.Frame(frame)
    sw_frame.pack(fill="x", pady=2)
    ttk.Button(sw_frame, text="Swagger Reg. Regular", command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['regime_regular']}/api/swagger-ui.html")).pack(side="left", expand=True, fill="x", padx=(0, 3))
    ttk.Button(sw_frame, text="Swagger Simples", command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['simples_nacional']}/api/swagger-ui.html")).pack(side="left", expand=True, fill="x", padx=3)
    ttk.Button(sw_frame, text="Swagger DANFSe", command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['danfse']}/api/swagger-ui/index.html")).pack(side="left", expand=True, fill="x", padx=(3, 0))

    ttk.Button(frame, text="Encerrar Hub e Motores", command=_tk_shutdown).pack(fill="x", pady=(10, 0))
    root.protocol("WM_DELETE_WINDOW", _tk_shutdown)

    def poll():
        def fetch():
            try:
                r = httpx.get(f"{app_url}/api/status", timeout=1.5)
                if r.status_code == 200:
                    data = r.json().get("engines", {})
                    labels = {
                        "regime_regular": "Regime Regular (18081)",
                        "simples_nacional": "Simples Nacional (18082)",
                        "danfse": "Gerador DANFSe (18083)",
                    }
                    for k, nome in labels.items():
                        info = data.get(k, {})
                        if info.get("ready"):
                            msg = f"[OK] {nome}: Pronto"
                        elif info.get("error"):
                            msg = f"[ERRO] {nome}: {info['error'][:45]}"
                        elif info.get("running"):
                            msg = f"[...] {nome}: Carregando..."
                        else:
                            msg = f"[PARADO] {nome}"
                        root.after(0, status_vars[k].set, msg)
            except Exception:
                pass

        threading.Thread(target=fetch, daemon=True).start()
        root.after(2000, poll)

    root.after(1200, poll)
    root.mainloop()


def parse_args():
    parser = argparse.ArgumentParser(description="Hub Local Calculadora Fiscal RFB - Jundiaí")
    parser.add_argument("--host", default="127.0.0.1", help="Host de bind do Hub (padrão: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18000, help="Porta HTTP do Hub (padrão: 18000)")
    parser.add_argument("--headless", action="store_true", help="Roda sem janela desktop Tkinter")
    parser.add_argument("--open-browser", action="store_true", help="Abre o navegador automaticamente mesmo em --headless")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()

    if is_hub_already_running(args.port):
        if args.open_browser or not args.headless:
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        print(f"Hub já está ativo em http://127.0.0.1:{args.port}. Nenhuma nova instância foi iniciada.")
        sys.exit(0)

    headless = args.headless or (
        os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")
    )
    if headless:
        run_headless(args.host, args.port, open_browser=args.open_browser)
    else:
        run_desktop_gui(args.host, args.port, open_browser=True)
