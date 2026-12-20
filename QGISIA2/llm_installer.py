# -*- coding: utf-8 -*-
"""Installation optionnelle du gateway IA dans un vendor isolé.

Aucun accès réseau à l'import du module, à la consultation du statut ou à
la vérification locale. Seule une demande explicite d'installation appelle
pip. Le marqueur est créé après vérification des imports dans un interpréteur
Python de même ABI que QGIS, et une installation incomplète n'est pas activée.
"""
from __future__ import annotations

import importlib.machinery
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional

try:
    from .error_handler import plugin_logger
except ImportError:
    class _FakeLogger:
        def info(self, msg):
            pass

    plugin_logger = _FakeLogger()

PLUGIN_DIR = Path(__file__).parent
VENDOR_DIR = PLUGIN_DIR / "vendor"
MARKER_FILE = VENDOR_DIR / ".installed"
DEBUG_LOG_FILE = PLUGIN_DIR / "install_debug.log"

# Versions épinglées existantes, alignées sur requirements.txt. La validité
# effective du resolver / des roues sur chaque installation QGIS reste à tester.
REQUIRED_PACKAGES = [
    "litellm==1.52.0",
    "pyyaml==6.0.2",
    "httpx==0.27.2",
    "tiktoken==0.8.0",
    "certifi==2024.8.30",
]
MIN_PIP_VERSION = "21.0"
_REQUIRED_IMPORTS = ("litellm", "yaml", "httpx", "tiktoken", "certifi")
_MARKER_VERSION = 1
_MAX_LOG_ENTRIES = 200

_install_lock = threading.Lock()
_log_file_lock = threading.Lock()
_install_in_progress = False
_install_thread: Optional[threading.Thread] = None
_install_logs: list[dict] = []
_install_status = {"stage": "idle", "progress": 0, "error": None, "done": False}


def _safe_message(message: str) -> str:
    """Redaction défensive pour les messages; aucune sortie pip brute en amont."""
    message = str(message)
    message = re.sub(r"https?://[^\s]+", "[URL masquée]", message, flags=re.I)
    message = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [masqué]", message)
    message = re.sub(
        r"(?i)\b(?:[\w-]*(?:api[_-]?key|token|password|passwd|secret|authorization)[\w-]*)"
        r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        "[credential masqué]", message,
    )
    message = re.sub(r"\b(?:sk-[A-Za-z0-9_-]+|nvapi-[A-Za-z0-9_-]+)\b", "[clé masquée]", message)
    return message.replace("\r", " ").replace("\n", " ")[:1000]


def _write_file_log(message: str, *, reset: bool = False) -> None:
    """Log synthétique local, jamais de stdout/stderr pip ni trace d'exception."""
    import datetime
    try:
        with _log_file_lock:
            if DEBUG_LOG_FILE.is_symlink():
                return
            flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if reset else os.O_APPEND)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(DEBUG_LOG_FILE, flags, 0o600)
            with os.fdopen(fd, "w" if reset else "a", encoding="utf-8") as handle:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
                if message:
                    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    handle.write(f"[{timestamp}] {_safe_message(message)}\n")
    except (OSError, ValueError):
        pass


def _log(stage: str, message: str, level: str = "info") -> None:
    """Mise à jour atomique; les E/S et callbacks restent hors du verrou."""
    stage = _safe_message(stage)
    message = _safe_message(message)
    level = level if level in {"info", "warning", "error"} else "info"
    entry = {"time": time.time(), "stage": stage, "message": message, "level": level}
    with _install_lock:
        _install_logs.append(entry)
        del _install_logs[:-_MAX_LOG_ENTRIES]
        _install_status["stage"] = stage
        if level == "error":
            _install_status["error"] = message
    log_line = f"[INSTALL:{stage}] {message}"
    try:
        plugin_logger.info(log_line)
    except Exception:
        pass  # Une erreur de logger ne doit pas bloquer l'installateur.
    _write_file_log(log_line)
    try:
        print(log_line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _set_progress(value: int) -> None:
    with _install_lock:
        _install_status["progress"] = value


def _report_progress(cb: Optional[Callable[[str], None]], message: str) -> None:
    if cb is not None:
        try:
            cb(message)
        except Exception:
            _log("callback", "Le callback de progression a échoué.", "warning")


def _fingerprint() -> dict:
    return {
        "version": list(sys.version_info[:2]),
        "implementation": sys.implementation.name,
        "bits": struct.calcsize("P") * 8,
        "soabi": sysconfig.get_config_var("SOABI") or "",
    }


_PYTHON_PROBE = (
    "import json, struct, sys, sysconfig; "
    "print(json.dumps({'version':list(sys.version_info[:2]),"
    "'implementation':sys.implementation.name,'bits':struct.calcsize('P')*8,"
    "'soabi':sysconfig.get_config_var('SOABI') or ''}))"
)


def _safe_child_env(*, pip: bool = False) -> dict[str, str]:
    """Sous-processus sans variables de clés du gateway ou PYTHONPATH hérité."""
    # PATH / DLL / framework nécessaires à QGIS et à Python embarqué.
    keep = {
        "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL",
        "LC_CTYPE", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "OSGEO4W_ROOT",
        "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PATHEXT",
    }
    # Autoriser les réglages pip/proxy/certificats explicites de l'utilisateur
    # uniquement pour son installation. Leurs valeurs ne sont JAMAIS loggées.
    if pip:
        keep |= {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                 "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    env = {
        name: value for name, value in os.environ.items()
        if name.upper() in keep or (pip and name.upper().startswith("PIP_")
                                    and name.upper() not in {"PIP_LOG", "PIP_REPORT"})
    }
    if not pip:
        env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    return env


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _python_candidates() -> list[Path]:
    """Candidats proches de Python/QGIS, jamais de lancement de qgis-bin.exe.

    Évite le PATH arbitraire: sys.prefix / exe.parent / BINDIR décrivent
    l'installation active. Le probe qui suit contrôle l'ABI effective.
    """
    major, minor = sys.version_info[:2]
    names = (
        ("python.exe", f"python{major}.exe", f"python{major}{minor}.exe")
        if sys.platform == "win32"
        else (f"python{major}.{minor}", f"python{major}", "python")
    )
    exe = Path(sys.executable) if sys.executable else None
    candidates = []
    # Sous QGIS, sys.executable peut être la GUI. Refuser ce nom avant tout probe.
    if exe and re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", exe.name, re.I):
        candidates.append(exe)
    dirs = []
    if exe:
        dirs.extend((exe.parent, exe.parent.parent / "bin"))
    for value in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix):
        if value:
            root = Path(value)
            dirs.extend((root, root / "bin", root / "Scripts"))
    bindir = sysconfig.get_config_var("BINDIR")
    if bindir:
        dirs.append(Path(bindir))
    candidates.extend(folder / name for folder in dirs for name in names)
    return list(dict.fromkeys(p for p in candidates if p.is_absolute() and p.is_file()))


def _resolve_python() -> Optional[str]:
    expected = _fingerprint()
    for path in _python_candidates():
        try:
            result = subprocess.run(
                [str(path), "-I", "-S", "-c", _PYTHON_PROBE],
                capture_output=True, text=True, timeout=8,
                stdin=subprocess.DEVNULL, env=_safe_child_env(),
                creationflags=_creation_flags(),
            )
            if result.returncode == 0 and json.loads(result.stdout) == expected:
                return str(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None


def _check_pip_version(python: Optional[str] = None) -> tuple[bool, str]:
    """Ne renvoie que le numéro de version reconnu ou une erreur synthétique."""
    python = python or _resolve_python()
    if python is None:
        return False, "interpréteur compatible non trouvé"
    try:
        result = subprocess.run(
            [python, "-I", "-m", "pip", "--version"],
            capture_output=True, text=True, timeout=15,
            stdin=subprocess.DEVNULL, env=_safe_child_env(pip=True),
            creationflags=_creation_flags(),
        )
        if result.returncode != 0:
            return False, "pip indisponible"
        match = re.match(r"^pip (\d+)\.(\d+)(?:\.(\d+))?\b", result.stdout.strip())
        if not match:
            return False, "version pip illisible"
        parts = [int(x) for x in match.groups() if x is not None]
        version = ".".join(str(x) for x in parts)
        return tuple(parts[:2]) >= (21, 0), version
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, "vérification pip impossible"


def _inside_vendor(filename: object, directory: Path) -> bool:
    try:
        if not isinstance(filename, (str, os.PathLike)):
            return False
        Path(filename).resolve().relative_to(directory.resolve())
        return True
    except (OSError, ValueError, TypeError):
        return False


def _vendor_in_use() -> bool:
    """Ne pas remplacer des modules déjà chargés par le processus QGIS."""
    for module in list(sys.modules.values()):
        try:
            filename = vars(module).get("__file__")
        except TypeError:
            continue
        if _inside_vendor(filename, VENDOR_DIR):
            return True
    return False


def _manifest() -> dict:
    return {"schema_version": _MARKER_VERSION, "python": _fingerprint(),
            "packages": REQUIRED_PACKAGES}


def _verified_marker() -> bool:
    try:
        if VENDOR_DIR.is_symlink() or MARKER_FILE.is_symlink():
            return False
        if json.loads(MARKER_FILE.read_text(encoding="utf-8")) != _manifest():
            return False
        # Le marqueur ne suffit pas si le dossier a été supprimé ou caché
        # par une installation globale. Contrôle sans exécuter de code tiers.
        importlib.machinery.PathFinder.invalidate_caches()
        for name in _REQUIRED_IMPORTS:
            spec = importlib.machinery.PathFinder.find_spec(name, [str(VENDOR_DIR)])
            if spec is None or not _inside_vendor(spec.origin, VENDOR_DIR):
                return False
        return True
    except (OSError, ValueError, TypeError, ImportError):
        return False


def _vendor_usable() -> bool:
    if not _verified_marker():
        return False
    existing = sys.modules.get("litellm")
    return existing is None or _inside_vendor(getattr(existing, "__file__", None), VENDOR_DIR)


def _prepend_vendor() -> None:
    path = str(VENDOR_DIR)
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)
    importlib.machinery.PathFinder.invalidate_caches()


def ensure_vendor_on_path() -> None:
    """N'active jamais un vendor partiel ou installé dans une autre ABI."""
    with _install_lock:
        if _install_in_progress:
            return
        if _vendor_usable():
            _prepend_vendor()


def is_vendor_ready() -> bool:
    """Statut local rapide; preuve import hors processus + provenance locale.

    N'importe ni LiteLLM ni ses dépendances et ne lance aucun subprocess.
    Ne certifie pas l'absence de conflits avec d'autres plugins dans le
    processus QGIS (une vraie installation/relance reste nécessaire).
    """
    with _install_lock:
        if _install_in_progress or not _vendor_usable():
            return False
        _prepend_vendor()
        return True


def get_install_status() -> dict:
    # Pas d'import coûteux ni d'appel à is_vendor_ready en tenant le verrou.
    with _install_lock:
        snapshot = {
            "status": _install_status["stage"],
            "progress": _install_status["progress"],
            "error": _install_status["error"],
            "done": _install_status["done"],
            "logs": [dict(entry) for entry in _install_logs],
            "in_progress": _install_in_progress,
        }
    snapshot["vendor_ready"] = False if snapshot["in_progress"] else is_vendor_ready()
    snapshot["debug_file"] = str(DEBUG_LOG_FILE) if DEBUG_LOG_FILE.exists() else None
    return snapshot


# Script exécuté par le véritable Python de QGIS, -I -S: pas de site système
# ni user, uniquement la stdlib et le candidat vendor. Le blocage réseau Python
# aide à garantir un import local, sans constituer un sandbox pour code tiers.
_VERIFY_SCRIPT = r'''
import importlib
import importlib.metadata
import json
import pathlib
import socket
import sys

vendor = pathlib.Path(sys.argv[1]).resolve()
pins = dict(p.split("==", 1) for p in json.loads(sys.argv[2]))
modules = json.loads(sys.argv[3])
def denied(*args, **kwargs):
    raise OSError("Network disabled during offline import verification")
socket.socket.connect = denied
socket.socket.connect_ex = denied
socket.create_connection = denied
socket.getaddrinfo = denied
sys.path.insert(0, str(vendor))
for package, expected_version in pins.items():
    if importlib.metadata.version(package) != expected_version:
        raise RuntimeError("Wrong direct dependency version")
for name in modules:
    module = importlib.import_module(name)
    pathlib.Path(module.__file__).resolve().relative_to(vendor)
'''


def _verify_vendor(python: str, directory: Path) -> bool:
    """Vérification d'import isolée, sans clés et sans sorties brutes."""
    if not directory.is_dir() or directory.is_symlink():
        return False
    try:
        result = subprocess.run(
            [python, "-I", "-S", "-c", _VERIFY_SCRIPT, str(directory),
             json.dumps(REQUIRED_PACKAGES), json.dumps(_REQUIRED_IMPORTS)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=90, env=_safe_child_env(), creationflags=_creation_flags(),
        )
        return result.returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _write_verified_marker(directory: Path) -> None:
    """Uniquement appelée après _verify_vendor == True; écriture atomique."""
    fd, filename = tempfile.mkstemp(prefix=".installed-", dir=directory)
    temporary = Path(filename)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_manifest(), handle)
        temporary.replace(directory / MARKER_FILE.name)
    finally:
        temporary.unlink(missing_ok=True)


def _failure(stage: str, message: str) -> dict:
    _log(stage, message, "error")
    return {"success": False, "error": message}


def _pip_install(progress_cb: Optional[Callable[[str], None]] = None, *, force: bool = False) -> Dict:
    """Installe dans un répertoire temporaire, vérifie, puis remplace atomiquement."""
    _log("init", "Recherche d'un interpréteur Python compatible QGIS.")
    python = _resolve_python()
    if python is None:
        return _failure("python", "Python compatible QGIS introuvable. Vérifiez l'installation Python de QGIS.")
    if VENDOR_DIR.is_symlink():
        return _failure("init", "Le dossier vendor est un lien symbolique ; installation refusée.")
    existing = sys.modules.get("litellm")
    if existing is not None and not _inside_vendor(getattr(existing, "__file__", None), VENDOR_DIR):
        return _failure("verify", "LiteLLM provenant d'une autre installation est déjà chargé ; relancez QGIS.")

    # Migration sans réseau des installations anciennes (marker 'ok') ou
    # interrompues : une vérification d'import probante permet de les réutiliser.
    if not force and VENDOR_DIR.is_dir():
        _log("verify", "Vérification locale du vendor existant.")
        if _verify_vendor(python, VENDOR_DIR):
            _write_verified_marker(VENDOR_DIR)
            return {"success": True, "already_installed": True}
    if VENDOR_DIR.exists() and _vendor_in_use():
        return _failure("verify", "Le vendor est utilisé par QGIS ; relancez QGIS avant de réessayer.")

    _report_progress(progress_cb, "Vérification de pip…")
    pip_ok, pip_ver = _check_pip_version(python)
    if not pip_ok:
        return _failure("pip", f"pip {MIN_PIP_VERSION}+ requis ({pip_ver}).")
    _log("pip", f"pip {pip_ver} compatible.")

    # Même volume que le vendor : renommer ne copie pas des fichiers partiels.
    try:
        VENDOR_DIR.parent.mkdir(parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix=".vendor-stage-", dir=VENDOR_DIR.parent))
    except OSError:
        return _failure("init", "Le dossier du plugin n'est pas inscriptible.")
    candidate = workspace / "vendor"
    backup = workspace / "previous-vendor"
    preserve_backup = False
    try:
        candidate.mkdir()
        cmd = [python, "-I", "-m", "pip", "install", "--target", str(candidate),
               "--upgrade", "--no-input", "--no-warn-script-location",
               "--disable-pip-version-check", *REQUIRED_PACKAGES]
        _log("download", "Installation des dépendances épinglées dans le dossier temporaire.")
        _report_progress(progress_cb, "Téléchargement des dépendances IA…")
        _set_progress(30)
        try:
            result = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=600, env=_safe_child_env(pip=True),
                creationflags=_creation_flags(),
            )
        except subprocess.TimeoutExpired:
            return _failure("pip", "Délai maximum pip dépassé (10 minutes).")
        except (OSError, ValueError, subprocess.SubprocessError):
            return _failure("pip", "Impossible de lancer pip.")
        if result.returncode != 0:
            return _failure("pip", f"Échec pip (code {result.returncode}). Vérifiez la disponibilité des versions, du réseau et des roues Python.")
        _set_progress(75)
        _log("verify", "Vérification des imports locaux (Python compatible, sans réseau).")
        if not _verify_vendor(python, candidate):
            return _failure("verify", "Les dépendances ne passent pas la vérification d'import locale.")
        _write_verified_marker(candidate)

        # Ne pas déplacer des DLL/modules importés entretemps dans QGIS.
        if VENDOR_DIR.exists() and _vendor_in_use():
            return _failure("verify", "Le vendor est désormais utilisé par QGIS ; relancez QGIS avant de réessayer.")
        if VENDOR_DIR.is_symlink():
            return _failure("verify", "Le dossier vendor est devenu un lien symbolique ; installation refusée.")
        had_previous = VENDOR_DIR.exists()
        try:
            if had_previous:
                VENDOR_DIR.replace(backup)
            candidate.replace(VENDOR_DIR)
        except OSError:
            # Ne jamais effacer la seule copie précédente si la restauration échoue.
            if backup.exists():
                try:
                    backup.replace(VENDOR_DIR)
                except OSError:
                    preserve_backup = True
                    return _failure("verify", "Activation et restauration impossibles ; copie précédente conservée dans un dossier .vendor-stage-.")
            return _failure("verify", "Activation du vendor impossible ; réessayez après avoir relancé QGIS.")
        return {"success": True, "already_installed": False}
    finally:
        if not preserve_backup:
            shutil.rmtree(workspace, ignore_errors=True)


def _reserve_locked(thread: threading.Thread) -> None:
    """Appelée sous _install_lock; aucune journalisation réentrante."""
    global _install_in_progress, _install_thread, _install_logs, _install_status
    _install_logs = []
    _install_status = {"stage": "starting", "progress": 0, "error": None, "done": False}
    _install_in_progress = True
    _install_thread = thread


def _run_reserved_install(progress_cb: Optional[Callable[[str], None]], force: bool) -> dict:
    global _install_in_progress, _install_thread
    result: dict = {"success": False, "already_installed": False, "error": "Installation interrompue."}
    try:
        # Remplace un éventuel debug log hérité (anciens logs pip bruts) au
        # prochain lancement explicite, sans exposer ou recopier son contenu.
        _write_file_log("", reset=True)
        _log("start", "Préparation du gateway IA.")
        if not force and _vendor_usable():
            result = {"success": True, "already_installed": True}
        else:
            result = _pip_install(progress_cb=progress_cb, force=force)
            result.setdefault("already_installed", False)
        if result["success"] and not _vendor_usable():
            result = _failure("verify", "Le vendor final n'est pas utilisable ; relancez QGIS.")
            result["already_installed"] = False
        if result["success"]:
            _prepend_vendor()
            _set_progress(100)
            _log("complete", "Gateway IA prêt.")
            _report_progress(progress_cb, "Gateway IA prêt.")
        else:
            _log("failed", result.get("error", "Échec de l'installation."), "error")
    except Exception:
        # Ne jamais renvoyer str(exc): une exception peut porter une URL, une
        # clé, un chemin privé ou une sortie pip. L'état reste retryable.
        result = {"success": False, "already_installed": False,
                  "error": "Erreur inattendue de l'installateur. Réessayez après relance de QGIS."}
        _log("failed", result["error"], "error")
    finally:
        with _install_lock:
            _install_status["stage"] = "complete" if result["success"] else "failed"
            _install_status["done"] = bool(result["success"])
            _install_status["error"] = None if result["success"] else result["error"]
            _install_in_progress = False
            _install_thread = None
            result["logs"] = [dict(entry) for entry in _install_logs]
    return result


def install_if_needed(
    progress_cb: Optional[Callable[[str], None]] = None,
    force: bool = False,
) -> Dict:
    """Entrée synchrone single-flight; aucune attente sur une installation active."""
    with _install_lock:
        if _install_in_progress:
            return {"success": False, "already_installed": False,
                    "error": "Installation déjà en cours.",
                    "logs": [dict(entry) for entry in _install_logs]}
        _reserve_locked(threading.current_thread())
    return _run_reserved_install(progress_cb, force)


def install_async(progress_cb: Optional[Callable[[str], None]] = None) -> threading.Thread:
    """Réserve le travail avant démarrage; les appels concurrents réutilisent le thread."""
    global _install_in_progress, _install_thread
    with _install_lock:
        if _install_in_progress and _install_thread is not None:
            return _install_thread
        thread = threading.Thread(target=_run_reserved_install, args=(progress_cb, False),
                                  daemon=True, name="QGISIAPlusInstaller")
        _reserve_locked(thread)
        try:
            thread.start()
        except RuntimeError:
            _install_status.update(stage="failed", error="Impossible de démarrer le thread d'installation.", done=False)
            _install_in_progress = False
            _install_thread = None
            raise RuntimeError("Impossible de démarrer le thread d'installation.") from None
    return thread


# N'ajoute à sys.path qu'un vendor vérifié auparavant.
ensure_vendor_on_path()
