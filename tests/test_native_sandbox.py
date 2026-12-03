"""The native tool sandbox (src/platform_engines/sandbox.py).

Unit tests pin the mode/fail-closed logic everywhere. The end-to-end tests run
the real iverilog/vvp and bash under bubblewrap and are skipped on hosts where
bubblewrap cannot create namespaces (macOS, Windows, locked-down CI runners).
They encode the attack that motivated the sandbox: a Verilog testbench reading
the backend's environment through /proc and printing it into the sim log.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from src.platform_engines import sandbox as sb

LEAK_TB = r"""
module tb;
  integer fd, c, n;
  initial begin
    fd = $fopen("%s", "r");
    if (fd == 0) $display("OPEN_FAILED");
    else begin
      n = 0;
      c = $fgetc(fd);
      while (c != -1 && n < 20000) begin
        if (c == 0) $write("\n"); else $write("%%c", c);
        c = $fgetc(fd); n = n + 1;
      end
    end
    $finish;
  end
endmodule
"""

WRITE_TB = r"""
module tb;
  integer fd;
  initial begin
    fd = $fopen("%s", "w");
    if (fd == 0) $display("WRITE_DENIED"); else begin $fdisplay(fd, "pwned"); $fclose(fd); $display("WROTE"); end
    $finish;
  end
endmodule
"""


@pytest.fixture
def sandbox_on(monkeypatch):
    monkeypatch.setenv("NATIVE_SANDBOX", "bwrap")
    sb.reset_sandbox_cache()
    yield
    sb.reset_sandbox_cache()


def _bwrap_usable() -> bool:
    if not shutil.which("bwrap"):
        return False
    try:
        return subprocess.run(
            ["bwrap", "--unshare-all", "--uid", "65534", "--gid", "65534", "--cap-drop", "ALL",
             "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev", "true"],
            capture_output=True, timeout=15,
        ).returncode == 0
    except Exception:
        return False


needs_bwrap = pytest.mark.skipif(not _bwrap_usable(), reason="bubblewrap cannot create namespaces here")
needs_iverilog = pytest.mark.skipif(not (shutil.which("iverilog") and shutil.which("vvp")),
                                    reason="iverilog not installed")


# ---------------------------------------------------------------------------
# Mode selection and fail-closed behavior (no bubblewrap needed)
# ---------------------------------------------------------------------------


def test_off_leaves_argv_alone(monkeypatch, tmp_path):
    monkeypatch.setenv("NATIVE_SANDBOX", "off")
    assert sb.wrap_argv(["vvp", "a.out"], str(tmp_path)) == ["vvp", "a.out"]


def test_required_mode_fails_closed_without_bwrap(monkeypatch, tmp_path):
    monkeypatch.setenv("NATIVE_SANDBOX", "bwrap")
    monkeypatch.setattr(sb, "_bwrap_path", lambda: None)
    sb.reset_sandbox_cache()
    try:
        with pytest.raises(sb.SandboxUnavailable):
            sb.wrap_argv(["vvp", "a.out"], str(tmp_path))
    finally:
        sb.reset_sandbox_cache()


def test_auto_mode_falls_back_without_bwrap(monkeypatch, tmp_path):
    monkeypatch.setenv("NATIVE_SANDBOX", "auto")
    monkeypatch.setattr(sb, "_bwrap_path", lambda: None)
    sb.reset_sandbox_cache()
    try:
        assert sb.wrap_argv(["vvp", "a.out"], str(tmp_path)) == ["vvp", "a.out"]
    finally:
        sb.reset_sandbox_cache()


def test_hosted_defaults_to_required(monkeypatch):
    from src.platform_engines.settings import reset_settings_cache

    monkeypatch.delenv("NATIVE_SANDBOX", raising=False)
    monkeypatch.setenv("SILICONCREW_HOSTED", "1")
    reset_settings_cache()
    try:
        assert sb.sandbox_mode() == "bwrap"
        monkeypatch.setenv("SILICONCREW_HOSTED", "0")
        reset_settings_cache()
        assert sb.sandbox_mode() == "auto"
    finally:
        reset_settings_cache()


def test_a_typo_in_the_mode_does_not_disable_isolation(monkeypatch):
    monkeypatch.setenv("NATIVE_SANDBOX", "of")
    assert sb.sandbox_mode() == "bwrap"


def test_untrusted_env_drops_backend_secrets(monkeypatch, tmp_path):
    for k in ("DATABASE_URL", "HOSTED_GEMINI_KEY", "WORKOS_API_KEY", "ANTHROPIC_API_KEY",
              "SILICONCREW_MASTER_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.setenv(k, "secret")
    env = sb.untrusted_env(str(tmp_path), {"SC_TOPLEVEL": "dut"})
    assert not {"DATABASE_URL", "HOSTED_GEMINI_KEY", "WORKOS_API_KEY", "ANTHROPIC_API_KEY",
                "SILICONCREW_MASTER_KEY", "GOOGLE_APPLICATION_CREDENTIALS"} & set(env)
    assert env["HOME"] == str(tmp_path)
    assert env["SC_TOPLEVEL"] == "dut"
    assert env["PATH"]


def test_prefix_has_no_network_readonly_root_and_one_writable_bind(tmp_path):
    argv = sb.bwrap_prefix(str(tmp_path))
    assert "--unshare-all" in argv          # includes the network namespace
    assert "--cap-drop" in argv and "ALL" in argv
    i = argv.index("--ro-bind")
    assert argv[i + 1:i + 3] == ["/", "/"]
    binds = [argv[j + 1] for j, a in enumerate(argv) if a == "--bind"]
    assert binds == [os.path.realpath(str(tmp_path))]


def test_the_whole_session_is_writable_from_a_run_dir(monkeypatch, tmp_path):
    """Simulations run in <ws>/sim_runs/sim_0001 but compile <ws>'s sources:
    the bind is the session workspace, never a sibling and never the root."""
    root = tmp_path / "scratch"
    run_dir = root / "sess-a" / "sim_runs" / "sim_0001"
    run_dir.mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_SCRATCH_DIR", str(root))
    assert sb.session_root(str(run_dir)) == os.path.realpath(str(root / "sess-a"))
    argv = sb.bwrap_prefix(str(run_dir))
    binds = [argv[j + 1] for j, a in enumerate(argv) if a == "--bind"]
    assert binds == [os.path.realpath(str(root / "sess-a"))]
    assert os.path.realpath(str(root)) in [argv[j + 1] for j, a in enumerate(argv) if a == "--tmpfs"]
    assert argv[argv.index("--chdir") + 1] == os.path.realpath(str(run_dir))


def test_native_engine_refuses_instead_of_running_unsandboxed(monkeypatch, tmp_path):
    import src.platform_engines.tool_engine as te

    monkeypatch.setenv("NATIVE_SANDBOX", "bwrap")
    monkeypatch.setattr(sb, "_bwrap_path", lambda: None)
    sb.reset_sandbox_cache()
    ran = []
    monkeypatch.setattr(te.subprocess, "Popen", lambda *a, **k: ran.append(a))
    try:
        res = te.NativeToolEngine().run(image="x", command="echo hi", cwd=str(tmp_path), timeout=5)
    finally:
        sb.reset_sandbox_cache()
    assert res["success"] is False
    assert "sandbox" in res["stderr"]
    assert ran == []


# ---------------------------------------------------------------------------
# End to end under real bubblewrap
# ---------------------------------------------------------------------------


@needs_bwrap
@needs_iverilog
def test_testbench_cannot_read_the_backend_environment(sandbox_on, monkeypatch, tmp_path):
    from src.tools import run_simulation as rs

    monkeypatch.setenv("SC_FAKE_PLATFORM_SECRET", "hunter2-do-not-leak")
    ws = tmp_path / "sess"
    ws.mkdir()
    out = []
    for target in ("/proc/self/environ", "/proc/1/environ"):
        (ws / "tb.v").write_text(LEAK_TB % target)
        comp = rs._compile([str(ws / "tb.v")], "sim.out", str(ws), 60)
        assert comp["returncode"] == 0, comp["stderr"]
        sim = rs._simulate("sim.out", str(ws), 60)
        out.append(sim["stdout"] + sim["stderr"])
    blob = "\n".join(out)
    assert "hunter2-do-not-leak" not in blob
    assert "SC_FAKE_PLATFORM_SECRET" not in blob


@needs_bwrap
@needs_iverilog
def test_testbench_cannot_write_outside_its_workspace(sandbox_on, tmp_path):
    from src.tools import run_simulation as rs

    ws = tmp_path / "sess"
    ws.mkdir()
    victim = tmp_path / "victim.txt"
    (ws / "tb.v").write_text(WRITE_TB % str(victim))
    assert rs._compile([str(ws / "tb.v")], "sim.out", str(ws), 60)["returncode"] == 0
    rs._simulate("sim.out", str(ws), 60)
    # Under /tmp the write lands in the sandbox's private tmpfs and vanishes;
    # elsewhere the read-only root refuses it. Either way the host is untouched.
    assert not victim.exists()

    # ...while writing inside the workspace still works (VCDs, logs).
    (ws / "tb.v").write_text(WRITE_TB % "inside.txt")
    assert rs._compile([str(ws / "tb.v")], "sim.out", str(ws), 60)["returncode"] == 0
    sim = rs._simulate("sim.out", str(ws), 60)
    assert "WROTE" in sim["stdout"]
    assert (ws / "inside.txt").read_text().strip() == "pwned"


@needs_bwrap
def test_native_engine_hides_siblings_network_and_host_processes(sandbox_on, monkeypatch, tmp_path):
    import src.platform_engines.tool_engine as te

    root = tmp_path / "scratch"
    mine, other = root / "sess-a", root / "sess-b"
    mine.mkdir(parents=True)
    other.mkdir()
    (other / "secret.v").write_text("module other_tenant; endmodule")
    monkeypatch.setenv("WORKSPACE_SCRATCH_DIR", str(root))
    monkeypatch.setenv("SC_FAKE_PLATFORM_SECRET", "hunter2-do-not-leak")

    script = (
        "ls ../sess-b 2>&1 || true; "
        "cat /proc/1/environ 2>/dev/null | tr '\\0' '\\n' || true; "
        "python3 -c \"import socket; s=socket.socket(); s.settimeout(3); "
        "print('NET_OK' if s.connect_ex(('169.254.169.254', 80)) == 0 else 'NO_NET')\" 2>&1 || echo NO_NET; "
        "touch /usr/sc_probe 2>&1 || echo RO_ROOT"
    )
    res = te.NativeToolEngine().run(image="x", command=script, cwd=str(mine), timeout=30)
    out = res["stdout"] + res["stderr"]
    assert "secret.v" not in out
    assert "hunter2-do-not-leak" not in out
    assert "NET_OK" not in out and "NO_NET" in out
    assert "RO_ROOT" in out


def test_a_workspace_that_is_itself_a_root_stays_whole(monkeypatch, tmp_path):
    """Single-workspace self-host (RTL_WORKSPACE is the workspace): a sim in
    <ws>/sim_runs/sim_0001 must bind <ws>, not <ws>/sim_runs."""
    ws = tmp_path / "ws"
    run_dir = ws / "sim_runs" / "sim_0001"
    run_dir.mkdir(parents=True)
    monkeypatch.setenv("RTL_WORKSPACE", str(ws))
    assert sb.session_root(str(run_dir)) == os.path.realpath(str(ws))
    assert sb.session_root(str(ws)) == os.path.realpath(str(ws))


def test_service_sockets_and_extra_masks_are_hidden(monkeypatch, tmp_path):
    sock_dir = tmp_path / "cloudsql"
    sock_dir.mkdir()
    monkeypatch.setenv("SANDBOX_EXTRA_MASKS", str(sock_dir))
    dirs, _ = sb._masks()
    assert os.path.realpath(str(sock_dir)) in dirs
    assert "/cloudsql" in sb._SERVICE_DIRS


def test_home_with_toolchains_masks_only_credentials(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "oss-cad-suite" / "bin").mkdir(parents=True)
    (home / ".netrc").write_text("machine x password y")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{home}/oss-cad-suite/bin{os.pathsep}/usr/bin")
    dirs, files = sb._masks()
    assert os.path.realpath(str(home)) not in dirs
    assert os.path.realpath(str(home / ".ssh")) in dirs
    assert str(home / ".netrc") in files

    monkeypatch.setenv("PATH", "/usr/bin")
    dirs, _ = sb._masks()
    assert os.path.realpath(str(home)) in dirs


def test_a_failed_probe_is_retried_later(monkeypatch):
    calls = []
    monkeypatch.setattr(sb, "_probe_bwrap", lambda: calls.append(1) or len(calls) > 1)
    sb.reset_sandbox_cache()
    try:
        assert sb._bwrap_works() is False
        assert sb._bwrap_works() is False and len(calls) == 1   # within the retry window
        monkeypatch.setattr(sb, "_PROBE_RETRY_SEC", 0.0)
        assert sb._bwrap_works() is True and len(calls) == 2
        assert sb._bwrap_works() is True and len(calls) == 2    # success is cached
    finally:
        sb.reset_sandbox_cache()


@needs_bwrap
def test_a_masked_service_dir_is_empty_inside(sandbox_on, monkeypatch, tmp_path):
    import src.platform_engines.tool_engine as te

    svc = tmp_path / "svc"
    svc.mkdir()
    (svc / "db.sock.info").write_text("secret socket")
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("SANDBOX_EXTRA_MASKS", str(svc))
    res = te.NativeToolEngine().run(image="x", command=f"ls -A {svc}; echo END", cwd=str(ws), timeout=30)
    assert "db.sock.info" not in res["stdout"] and "END" in res["stdout"]
