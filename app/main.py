import os
import sys
import time
import signal
import threading
import webbrowser
from pathlib import Path

# Garante import correto tanto via `python app/main.py` quanto via PyInstaller
if getattr(sys, "frozen", False):
    ROOT_FOR_IMPORT = str(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)))
else:
    ROOT_FOR_IMPORT = str(Path(__file__).resolve().parent.parent)

if ROOT_FOR_IMPORT not in sys.path:
    sys.path.insert(0, ROOT_FOR_IMPORT)

# Evita erro do uvicorn quando empacotado com PyInstaller --windowed no Windows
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

from app.server import app, manager

APP_HOST = "127.0.0.1"
APP_PORT = 18000
APP_URL = f"http://{APP_HOST}:{APP_PORT}"


def start_uvicorn():
    config = uvicorn.Config(
        app,
        host=APP_HOST,
        port=APP_PORT,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)
    server.run()


def wait_for_fastapi_and_open_browser(open_browser: bool = True):
    for _ in range(40):
        try:
            r = httpx.get(f"{APP_URL}/api/status", timeout=1.0)
            if r.status_code == 200:
                if open_browser:
                    webbrowser.open(APP_URL)
                return
        except Exception:
            time.sleep(0.25)


def run_headless():
    print("====================================================")
    print(" Calculadora Fiscal RFB - Jundiaí (Modo Headless)   ")
    print("====================================================")
    print(f"Interface Web: {APP_URL}")
    print("Iniciando motores da Receita Federal...")

    threading.Thread(target=start_uvicorn, daemon=True).start()
    manager.start_all()

    def handle_sig(signum, frame):
        print("\nEncerrando motores da RFB...")
        manager.stop_all()
        os._exit(0)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    print("Pronto! Pressione Ctrl+C para encerrar todos os serviços.")
    while True:
        time.sleep(1)


def run_desktop_gui():
    import tkinter as tk
    from tkinter import ttk

    threading.Thread(target=start_uvicorn, daemon=True).start()
    threading.Thread(target=manager.start_all, daemon=True).start()
    threading.Thread(target=wait_for_fastapi_and_open_browser, args=(True,), daemon=True).start()

    root = tk.Tk()
    root.title("Calculadora Fiscal RFB - Jundiaí")
    root.geometry("470x320")
    root.resizable(False, False)

    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)

    ttk.Label(
        frame,
        text="Calculadora Fiscal Offline (RFB)",
        font=("Segoe UI", 13, "bold"),
    ).pack(anchor="w")

    ttk.Label(
        frame,
        text="Mantenha esta janela aberta enquanto usa o navegador.",
        font=("Segoe UI", 9),
    ).pack(anchor="w", pady=(2, 12))

    status_vars = {
        "regime_regular": tk.StringVar(value="Regime Regular (18081): Iniciando..."),
        "simples_nacional": tk.StringVar(value="Simples Nacional (18082): Iniciando..."),
        "danfse": tk.StringVar(value="Gerador DANFSe (18083): Iniciando..."),
    }

    for var in status_vars.values():
        ttk.Label(frame, textvariable=var, font=("Segoe UI", 9)).pack(anchor="w", pady=2)

    btn_frame = ttk.Frame(frame)
    btn_frame.pack(fill="x", pady=(18, 6))

    ttk.Button(
        btn_frame,
        text="Abrir Interface no Navegador",
        command=lambda: webbrowser.open(APP_URL),
    ).pack(fill="x", pady=4)

    sw_frame = ttk.Frame(frame)
    sw_frame.pack(fill="x", pady=2)
    ttk.Button(
        sw_frame,
        text="Swagger Reg. Regular",
        command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['regime_regular']}/api/swagger-ui.html"),
    ).pack(side="left", expand=True, fill="x", padx=(0, 3))
    ttk.Button(
        sw_frame,
        text="Swagger Simples",
        command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['simples_nacional']}/api/swagger-ui.html"),
    ).pack(side="left", expand=True, fill="x", padx=3)
    ttk.Button(
        sw_frame,
        text="Swagger DANFSe",
        command=lambda: webbrowser.open(f"http://127.0.0.1:{manager.ports['danfse']}/api/swagger-ui/index.html"),
    ).pack(side="left", expand=True, fill="x", padx=(3, 0))

    def shutdown():
        for k in status_vars:
            status_vars[k].set("Encerrando processos...")
        root.update_idletasks()
        manager.stop_all()
        root.destroy()
        os._exit(0)

    ttk.Button(frame, text="Encerrar Programa", command=shutdown).pack(fill="x", pady=(10, 0))
    root.protocol("WM_DELETE_WINDOW", shutdown)

    def poll():
        def fetch():
            try:
                r = httpx.get(f"{APP_URL}/api/status", timeout=1.5)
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


if __name__ == "__main__":
    headless = "--headless" in sys.argv or (
        os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")
    )
    if headless:
        run_headless()
    else:
        run_desktop_gui()
