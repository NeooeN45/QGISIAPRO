"""Offline installer contracts: no actual pip, network or QGIS subprocess."""
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "QGISIA2"))
import llm_installer as installer  # noqa: E402


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    vendor = tmp_path / "vendor"
    monkeypatch.setattr(installer, "VENDOR_DIR", vendor)
    monkeypatch.setattr(installer, "MARKER_FILE", vendor / ".installed")
    monkeypatch.setattr(installer, "DEBUG_LOG_FILE", tmp_path / "install_debug.log")
    monkeypatch.setattr(installer, "_install_lock", threading.Lock())
    monkeypatch.setattr(installer, "_install_in_progress", False)
    monkeypatch.setattr(installer, "_install_thread", None)
    monkeypatch.setattr(installer, "_install_logs", [])
    monkeypatch.setattr(installer, "_install_status",
                        {"stage": "idle", "progress": 0, "error": None, "done": False})
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("real subprocess forbidden")))
    monkeypatch.setattr(installer.plugin_logger, "info", Mock())
    yield vendor
    assert not installer._install_in_progress


def make_packages(directory):
    directory.mkdir(exist_ok=True)
    for name in installer._REQUIRED_IMPORTS:
        package = directory / name
        package.mkdir(exist_ok=True)
        (package / "__init__.py").write_text("", encoding="utf-8")


def fake_install(directory, monkeypatch, *, verification=True):
    python = "/fake/compatible/python"
    monkeypatch.setattr(installer, "_resolve_python", lambda: python)
    monkeypatch.setattr(installer, "_check_pip_version", lambda arg: (True, "24.0"))

    def run(cmd, **kwargs):
        assert cmd[:5] == [python, "-I", "-m", "pip", "install"]
        assert "--no-input" in cmd
        assert kwargs["stdout"] == subprocess.DEVNULL
        assert kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 600
        make_packages(Path(cmd[cmd.index("--target") + 1]))
        return SimpleNamespace(returncode=0)

    def verify(arg, candidate):
        assert arg == python
        assert not (candidate / installer.MARKER_FILE.name).exists()
        return verification

    monkeypatch.setattr(subprocess, "run", Mock(side_effect=run))
    monkeypatch.setattr(installer, "_verify_vendor", Mock(side_effect=verify))


def test_legacy_marker_never_activates_vendor(isolate):
    make_packages(isolate)
    installer.MARKER_FILE.write_text("ok", encoding="utf-8")
    installer.ensure_vendor_on_path()
    assert str(isolate) not in sys.path
    assert not installer.is_vendor_ready()
    assert not installer.get_install_status()["vendor_ready"]
    subprocess.run.assert_not_called()


def test_verified_marker_needs_all_local_packages(isolate):
    make_packages(isolate)
    installer._write_verified_marker(isolate)
    assert installer.is_vendor_ready()
    assert sys.path[0] == str(isolate)
    (isolate / "yaml" / "__init__.py").unlink()
    assert not installer.is_vendor_ready()
    subprocess.run.assert_not_called()


def test_global_litellm_blocks_vendor_activation(isolate, monkeypatch):
    make_packages(isolate)
    installer._write_verified_marker(isolate)
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(__file__="/global/litellm.py"))
    assert not installer.is_vendor_ready()
    assert str(isolate) not in sys.path


def test_qgis_executable_is_not_launched(monkeypatch, tmp_path):
    import sysconfig

    gui = tmp_path / "qgis-bin"
    python = tmp_path / f"python{sys.version_info.major}.{sys.version_info.minor}"
    gui.touch()
    python.touch()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "executable", str(gui))
        for name in ("prefix", "base_prefix", "exec_prefix", "base_exec_prefix"):
            patch.setattr(sys, name, str(tmp_path))
        patch.setattr(sysconfig, "get_config_var", lambda name: str(tmp_path))
        paths = installer._python_candidates()
    assert paths == [python]


def test_python_probe_requires_compatible_abi(monkeypatch):
    bad = Path("/fake/python3.9")
    good = Path("/fake/python3.11")
    monkeypatch.setattr(installer, "_python_candidates", lambda: [bad, good])
    expected = installer._fingerprint()
    wrong = {**expected, "bits": 32 if expected["bits"] == 64 else 64}
    subprocess.run.side_effect = [
        SimpleNamespace(returncode=0, stdout=json.dumps(wrong)),
        SimpleNamespace(returncode=0, stdout=json.dumps(expected)),
    ]
    assert installer._resolve_python() == str(good)
    assert subprocess.run.call_count == 2


def test_no_compatible_python_is_retryable(monkeypatch):
    monkeypatch.setattr(installer, "_resolve_python", lambda: None)
    result = installer.install_if_needed()
    assert not result["success"]
    assert "Python compatible" in result["error"]
    assert not installer.get_install_status()["in_progress"]
    subprocess.run.assert_not_called()


def test_install_marks_only_after_verification(isolate, monkeypatch):
    fake_install(isolate, monkeypatch)
    result = installer.install_if_needed()
    assert result["success"]
    assert not result["already_installed"]
    assert installer.MARKER_FILE.is_file()
    assert json.loads(installer.MARKER_FILE.read_text()) == installer._manifest()
    assert installer.is_vendor_ready()
    state = installer.get_install_status()
    assert state["done"] and state["progress"] == 100
    assert not state["in_progress"] and state["error"] is None
    assert not list(isolate.parent.glob(".vendor-stage-*"))


def test_failing_import_no_marker_then_retry(isolate, monkeypatch):
    fake_install(isolate, monkeypatch, verification=False)
    result = installer.install_if_needed()
    assert not result["success"]
    assert not isolate.exists()
    assert not installer.get_install_status()["done"]
    assert not list(isolate.parent.glob(".vendor-stage-*"))
    fake_install(isolate, monkeypatch)
    assert installer.install_if_needed()["success"]


def test_force_failure_preserves_working_vendor(isolate, monkeypatch):
    make_packages(isolate)
    installer._write_verified_marker(isolate)
    sentinel = isolate / "keep"
    sentinel.touch()
    fake_install(isolate, monkeypatch, verification=False)
    assert not installer.install_if_needed(force=True)["success"]
    assert sentinel.exists()
    assert installer.is_vendor_ready()


def test_legacy_vendor_can_be_reverified_without_pip(isolate, monkeypatch):
    make_packages(isolate)
    installer.MARKER_FILE.write_text("ok", encoding="utf-8")
    monkeypatch.setattr(installer, "_resolve_python", lambda: "/fake/python")
    monkeypatch.setattr(installer, "_verify_vendor", Mock(return_value=True))
    assert installer.install_if_needed()["already_installed"]
    assert installer.is_vendor_ready()
    subprocess.run.assert_not_called()


@pytest.mark.parametrize("outcome", ["exit", "exception", "timeout"])
def test_failed_pip_cannot_expose_secrets(isolate, monkeypatch, capsys, outcome):
    fake_install(isolate, monkeypatch)
    secret = "username:super-private-password@example.test"
    output = "https://" + secret

    def fail(*args, **kwargs):
        if outcome == "exception":
            raise OSError(output)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired([output], 600, output=output)
        return SimpleNamespace(returncode=7, stdout=output, stderr=output)

    subprocess.run.side_effect = fail
    result = installer.install_if_needed()
    assert not result["success"]
    assert not installer.MARKER_FILE.exists()
    for data in (result, installer.get_install_status(),
                 installer.DEBUG_LOG_FILE.read_text(), capsys.readouterr()):
        assert secret not in str(data)
    assert installer.get_install_status()["status"] == "failed"
    fake_install(isolate, monkeypatch)
    assert installer.install_if_needed()["success"]


def test_pip_version_redacts_unrecognized_output(monkeypatch):
    child = SimpleNamespace(returncode=1, stdout="secret", stderr="secret")
    subprocess.run.side_effect = None
    subprocess.run.return_value = child
    assert installer._check_pip_version("/fake/python") == (False, "pip indisponible")
    child.returncode = 0
    child.stdout = "pip 24.0 from /private/path"
    assert installer._check_pip_version("/fake/python") == (True, "24.0")


def test_verify_invocation_is_offline_and_key_free(isolate, monkeypatch):
    isolate.mkdir()
    monkeypatch.setenv("OPENAI_API_KEY", "sensitive")
    monkeypatch.setenv("PYTHONPATH", "/foreign")
    monkeypatch.setenv("PIP_LOG", "/unsafe/raw.log")
    subprocess.run.side_effect = None
    subprocess.run.return_value = SimpleNamespace(returncode=0)
    assert installer._verify_vendor("/fake/python", isolate)
    args, kwargs = subprocess.run.call_args
    assert args[0][:4] == ["/fake/python", "-I", "-S", "-c"]
    assert "socket.socket.connect = denied" in args[0][4]
    assert kwargs["env"]["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert "OPENAI_API_KEY" not in kwargs["env"]
    assert "PYTHONPATH" not in kwargs["env"]
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert "PIP_LOG" not in installer._safe_child_env(pip=True)


def test_async_single_flight_and_reentrant_callback(isolate, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def fake_pip(progress_cb=None, *, force=False):
        calls.append("pip")
        installer._report_progress(progress_cb, "progress")
        started.set()
        if not release.wait(5):
            return {"success": False, "error": "test timeout"}
        make_packages(isolate)
        installer._write_verified_marker(isolate)
        return {"success": True}

    def callback(_message):
        assert installer.get_install_status()["in_progress"]
        raise RuntimeError("secret callback error")

    monkeypatch.setattr(installer, "_pip_install", fake_pip)
    thread = installer.install_async(callback)
    try:
        assert started.wait(2)
        assert installer.install_async() is thread
        assert not installer.install_if_needed()["success"]
        assert installer.get_install_status()["in_progress"]
        assert not installer.is_vendor_ready()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert calls == ["pip"]
    assert installer.get_install_status()["done"]
    assert installer.is_vendor_ready()
    assert "secret callback error" not in str(installer.get_install_status())


def test_thread_start_failure_releases_reservation(monkeypatch, isolate):
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError("secret")))
        with pytest.raises(RuntimeError, match="Impossible de démarrer"):
            installer.install_async()
        assert not installer.get_install_status()["in_progress"]
    fake_install(isolate, monkeypatch)
    assert installer.install_if_needed()["success"]


def test_swap_failure_restores_previous_vendor(isolate, monkeypatch):
    make_packages(isolate)
    installer._write_verified_marker(isolate)
    sentinel = isolate / "previous"
    sentinel.touch()
    fake_install(isolate, monkeypatch)
    replace = Path.replace

    def fail_stage_swap(self, target):
        if self.name == "vendor" and self.parent.name.startswith(".vendor-stage-"):
            raise OSError("private path")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_stage_swap)
    assert not installer.install_if_needed(force=True)["success"]
    assert sentinel.exists()
    assert installer.is_vendor_ready()
