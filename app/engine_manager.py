import os
import sys
import glob
import time
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional
import httpx


def get_runtime_root() -> Path:
    """Pasta onde ficam engines/, calculadora/, jre-win/ e logs/."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """Pasta onde ficam os templates empacotados (suporta PyInstaller, Embeddable e dev)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", get_runtime_root()))
    return Path(__file__).resolve().parent.parent


class EngineManager:
    def __init__(self, bind_host: str = "127.0.0.1"):
        self.bind_host = bind_host
        self.runtime_root = get_runtime_root()
        self.bundle_dir = get_bundle_dir()
        self.engines_dir = self.runtime_root / "engines"
        self.logs_dir = self.runtime_root / "logs"
        self.db_file = self.runtime_root / "calculadora" / "db" / "calculadora-pro.db"

        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.ports = {
            "regime_regular": 18081,
            "simples_nacional": 18082,
            "danfse": 18083,
        }

        self.processes: Dict[str, Optional[subprocess.Popen]] = {
            "regime_regular": None,
            "simples_nacional": None,
            "danfse": None,
        }
        self._log_files: Dict[str, Any] = {}
        self.start_errors: Dict[str, str] = {}

    def _find_java(self) -> Optional[str]:
        if os.name == "nt":
            bundled = self.runtime_root / "jre-win" / "bin" / "java.exe"
            if bundled.exists():
                return str(bundled)
        else:
            bundled = self.runtime_root / "jre-linux" / "bin" / "java"
            if bundled.exists():
                return str(bundled)
        return shutil.which("java")

    def _find_jar(self, pattern: str) -> Optional[Path]:
        matches = sorted(glob.glob(str(self.engines_dir / pattern)))
        matches = [m for m in matches if not m.endswith(".original")]
        return Path(matches[0]) if matches else None

    def _find_danfse_bin(self) -> Optional[Path]:
        name = "danfse.exe" if os.name == "nt" else "danfse"
        candidate = self.engines_dir / name
        return candidate if candidate.exists() else None

    def _creation_flags(self) -> int:
        if os.name == "nt":
            return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return 0

    def start_engine(self, key: str):
        proc = self.processes.get(key)
        if proc is not None and proc.poll() is None:
            return

        self.start_errors.pop(key, None)
        log_path = self.logs_dir / f"{key}.log"
        log_f = open(log_path, "w", encoding="utf-8", errors="replace")
        self._log_files[key] = log_f

        try:
            if key in ("regime_regular", "simples_nacional"):
                java_bin = self._find_java()
                if not java_bin:
                    self.start_errors[key] = "Java 25 não encontrado (jre-win ou PATH)."
                    log_f.write(self.start_errors[key] + "\n")
                    log_f.flush()
                    return

                if not self.db_file.exists():
                    self.start_errors[key] = f"Banco SQLite não encontrado em: {self.db_file}"
                    log_f.write(self.start_errors[key] + "\n")
                    log_f.flush()
                    return

                pattern = "*regime*.jar" if key == "regime_regular" else "*simples*.jar"
                jar_path = self._find_jar(pattern)
                if not jar_path:
                    self.start_errors[key] = f"JAR ({pattern}) não encontrado em {self.engines_dir}"
                    log_f.write(self.start_errors[key] + "\n")
                    log_f.flush()
                    return

                cmd = [
                    java_bin,
                    "-Xms128m",
                    "-Xmx512m",
                    "-Dspring.profiles.active=offline",
                    f"-Dserver.address={self.bind_host}",
                    f"-Dserver.port={self.ports[key]}",
                    "-jar",
                    str(jar_path),
                ]
                self.processes[key] = subprocess.Popen(
                    cmd,
                    cwd=str(self.runtime_root),
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    creationflags=self._creation_flags(),
                )

            elif key == "danfse":
                bin_path = self._find_danfse_bin()
                if not bin_path:
                    self.start_errors[key] = f"Binário danfse não encontrado em {self.engines_dir}"
                    log_f.write(self.start_errors[key] + "\n")
                    log_f.flush()
                    return

                env = os.environ.copy()
                env["SERVER_PORT"] = str(self.ports["danfse"])
                env["SERVER_HOST"] = self.bind_host
                self.processes[key] = subprocess.Popen(
                    [str(bin_path)],
                    cwd=str(self.runtime_root),
                    env=env,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    creationflags=self._creation_flags(),
                )
        except Exception as exc:
            self.start_errors[key] = str(exc)
            log_f.write(f"Erro ao iniciar {key}: {exc}\n")
            log_f.flush()

    def start_all(self):
        for key in ("regime_regular", "simples_nacional", "danfse"):
            self.start_engine(key)

    def stop_all(self):
        for key, proc in self.processes.items():
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

        deadline = time.time() + 5.0
        for key, proc in self.processes.items():
            if proc is not None and proc.poll() is None:
                remaining = max(0.1, deadline - time.time())
                try:
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            self.processes[key] = None

        for key, f in list(self._log_files.items()):
            try:
                f.close()
            except Exception:
                pass
            self._log_files.pop(key, None)

    def restart_all(self):
        self.stop_all()
        time.sleep(0.5)
        self.start_all()

    async def get_status(self) -> Dict[str, Any]:
        checks = {
            "regime_regular": f"http://127.0.0.1:{self.ports['regime_regular']}/api/calculadora/dados-abertos/versao",
            "simples_nacional": f"http://127.0.0.1:{self.ports['simples_nacional']}/api/versao",
            "danfse": f"http://127.0.0.1:{self.ports['danfse']}/health/ready",
        }
        swaggers = {
            "regime_regular": f"http://127.0.0.1:{self.ports['regime_regular']}/api/swagger-ui.html",
            "simples_nacional": f"http://127.0.0.1:{self.ports['simples_nacional']}/api/swagger-ui.html",
            "danfse": f"http://127.0.0.1:{self.ports['danfse']}/api/swagger-ui/index.html",
        }

        engines_info: Dict[str, Any] = {}
        async with httpx.AsyncClient(timeout=2.0) as client:
            for key, url in checks.items():
                proc = self.processes.get(key)
                running = proc is not None and proc.poll() is None
                ready = False
                details = None
                err = self.start_errors.get(key)

                if running:
                    try:
                        resp = await client.get(url)
                        if resp.status_code < 500:
                            ready = True
                            try:
                                details = resp.json()
                            except Exception:
                                details = resp.text[:200]
                    except Exception:
                        ready = False
                elif proc is not None and proc.poll() is not None and not err:
                    err = f"Processo encerrou (código {proc.returncode}). Veja os logs."

                engines_info[key] = {
                    "running": running,
                    "ready": ready,
                    "port": self.ports[key],
                    "swagger_url": swaggers[key],
                    "error": err,
                    "details": details,
                }

        db_exists = self.db_file.exists()
        ver_meta = engines_info["regime_regular"].get("details")
        if not isinstance(ver_meta, dict):
            ver_meta = engines_info["simples_nacional"].get("details")
        if not isinstance(ver_meta, dict):
            ver_meta = {}

        hub_ready = db_exists and all(e["ready"] for e in engines_info.values())

        return {
            "hub_ready": hub_ready,
            "versao_hub": "0.3.0",
            "versao_app": ver_meta.get("versaoApp"),
            "versao_db": ver_meta.get("versaoDb"),
            "data_versao_db": ver_meta.get("dataVersaoDb"),
            "db_exists": db_exists,
            "db_path": str(self.db_file),
            "engines": engines_info,
        }

    def read_log(self, key: str, max_lines: int = 120) -> str:
        if key not in self.ports:
            return "Motor inválido."
        log_path = self.logs_dir / f"{key}.log"
        if not log_path.exists():
            return "Arquivo de log ainda não foi criado."
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-max_lines:])
        except Exception as exc:
            return f"Erro ao ler log: {exc}"
