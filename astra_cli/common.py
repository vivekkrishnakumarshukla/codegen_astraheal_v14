from __future__ import annotations
import json, os, shutil, subprocess, sys, threading, queue, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: str | Path, data: Any) -> Path:
    p = Path(path).expanduser().resolve() if not isinstance(path, Path) else path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return p


def read_json(path: str | Path) -> dict[str, Any]:
    p = Path(path).expanduser().resolve()
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {p}")
    return data


def emit(data: Any, out: str = "") -> int:
    if out:
        p = write_json(out, data)
        if isinstance(data, dict): data.setdefault("artifact", str(p))
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    return 0 if not isinstance(data, dict) or data.get("ok", True) else 1


def which(name: str) -> str:
    return shutil.which(name) or ""


def run(cmd: list[str], *, cwd: str | Path | None = None, input_text: str = "", timeout: int = 600, extra_env: dict[str, str] | None = None) -> dict[str, Any]:
    try:
        env = os.environ.copy(); env.update({str(k): str(v) for k, v in (extra_env or {}).items()})
        p = subprocess.run(cmd, cwd=str(cwd or ROOT), input=input_text or None, text=True,
                           capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        return {"ok": p.returncode == 0, "returncode": p.returncode, "command": cmd,
                "stdout": p.stdout, "stderr": p.stderr}
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "returncode": 124, "command": cmd, "stdout": exc.stdout or "", "stderr": f"Timed out after {timeout}s"}
    except Exception as exc:
        return {"ok": False, "returncode": 1, "command": cmd, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}



def run_streaming(
    cmd: list[str], *, cwd: str | Path | None = None, input_text: str = "", timeout: int = 600,
    extra_env: dict[str, str] | None = None, on_stdout_line: Callable[[str], None] | None = None,
    on_stderr_line: Callable[[str], None] | None = None, heartbeat_message: str = "", heartbeat_seconds: int = 12,
    capture_limit: int = 2_000_000,
) -> dict[str, Any]:
    """Run a subprocess while emitting concise activity/heartbeat callbacks.

    Full raw process output is captured (bounded for memory safety) for audit files,
    but it is never printed unless the supplied callbacks explicitly summarize it.
    """
    from .progress import progress
    started = time.monotonic()
    env = os.environ.copy(); env.update({str(k): str(v) for k, v in (extra_env or {}).items()})
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd or ROOT), stdin=subprocess.PIPE if input_text else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env=env, bufsize=1,
        )
        if input_text and proc.stdin is not None:
            proc.stdin.write(input_text)
            proc.stdin.close()

        q: queue.Queue[tuple[str, str | None]] = queue.Queue()
        def reader(name: str, stream) -> None:
            try:
                for line in iter(stream.readline, ""):
                    q.put((name, line))
            finally:
                q.put((name, None))
        threads = [
            threading.Thread(target=reader, args=("stdout", proc.stdout), daemon=True),
            threading.Thread(target=reader, args=("stderr", proc.stderr), daemon=True),
        ]
        for t in threads: t.start()
        chunks = {"stdout": [], "stderr": []}; sizes = {"stdout": 0, "stderr": 0}
        finished = set(); last_heartbeat = started
        timed_out = False
        while len(finished) < 2:
            now_mono = time.monotonic()
            if timeout and now_mono - started > timeout:
                timed_out = True
                proc.kill()
                break
            try:
                name, line = q.get(timeout=0.5)
            except queue.Empty:
                line = ""; name = ""
            if line is None and name:
                finished.add(name)
            elif line:
                if sizes[name] < capture_limit:
                    remaining = capture_limit - sizes[name]
                    piece = line[:remaining]
                    chunks[name].append(piece); sizes[name] += len(piece)
                cb = on_stdout_line if name == "stdout" else on_stderr_line
                if cb:
                    try: cb(line)
                    except Exception: pass
            if heartbeat_message and now_mono - last_heartbeat >= max(5, int(heartbeat_seconds)):
                elapsed = int(now_mono - started)
                progress("Working", f"{heartbeat_message} ({elapsed}s elapsed)")
                last_heartbeat = now_mono
        try:
            rc = proc.wait(timeout=5)
        except Exception:
            proc.kill(); rc = proc.wait()
        stdout = "".join(chunks["stdout"]); stderr = "".join(chunks["stderr"])
        if timed_out:
            return {"ok": False, "returncode": 124, "command": cmd, "stdout": stdout, "stderr": f"Timed out after {timeout}s", "elapsed_seconds": round(time.monotonic()-started, 3)}
        return {"ok": rc == 0, "returncode": rc, "command": cmd, "stdout": stdout, "stderr": stderr, "elapsed_seconds": round(time.monotonic()-started, 3)}
    except Exception as exc:
        return {"ok": False, "returncode": 1, "command": cmd, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "elapsed_seconds": round(time.monotonic()-started, 3)}


def _codex_event_summary(line: str) -> str:
    """Translate Codex JSONL into stable, low-noise operator activity labels."""
    raw = str(line or "").strip()
    if not raw:
        return ""
    try:
        event = json.loads(raw)
    except Exception:
        return ""
    if not isinstance(event, dict):
        return ""
    etype = str(event.get("type") or event.get("event") or "").lower()
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    itype = str(item.get("type") or "").lower()
    blob = (etype + " " + itype + " " + str(item.get("name") or "") + " " + str(event.get("name") or "")).lower()
    if "thread" in blob and "start" in blob: return "Codex session started"
    if "turn" in blob and "start" in blob: return "Codex is analyzing framework and testcase intent"
    if "mcp" in blob or "browser_" in blob or "playwright" in blob and "tool" in blob: return "Codex is grounding missing UI interactions with Playwright MCP"
    if "file_change" in blob or "patch" in blob or "edit" in blob: return "Codex is updating testcase-scoped source files"
    if "command" in blob or "exec" in itype: return "Codex is inspecting or validating the target repository"
    if "agent_message" in blob or "message" == itype: return "Codex generation response is being finalized"
    if "turn" in blob and ("complete" in blob or "finish" in blob): return "Codex generation completed"
    return ""

def codex_status() -> dict[str, Any]:
    codex = which("codex")
    if not codex:
        return {"ok": False, "installed": False, "message": "Codex CLI is not in PATH."}
    status = run([codex, "login", "status"], timeout=20)
    return {"ok": status["ok"], "installed": True, "path": codex,
            "login": {k: status[k] for k in ("ok", "returncode", "stdout", "stderr")}}


def configure_codex_mcp(headless: bool = False, force_reconfigure: bool = False) -> dict[str, Any]:
    codex = which("codex")
    if not codex:
        return {"ok": False, "message": "Codex CLI not found. Install/authenticate Codex, then rerun configure-mcp."}
    listing = run([codex, "mcp", "list"], timeout=30)
    already = "playwright" in ((listing.get("stdout") or "") + (listing.get("stderr") or "")).lower()
    action = {"ok": True, "skipped": True, "message": "Playwright MCP already registered in Codex."}
    if already and force_reconfigure:
        removed = run([codex, "mcp", "remove", "playwright"], timeout=60)
        already = False if removed.get("ok") else True
        action = {"ok": bool(removed.get("ok")), "skipped": False, "message": "Existing Playwright MCP registration removed for browser-strategy refresh.", "remove": removed}
    if not already:
        cmd = [codex, "mcp", "add", "playwright", "--", "npx", "-y", "@playwright/mcp@latest"]
        if headless: cmd.append("--headless")
        added = run(cmd, timeout=120)
        action = {"ok": bool(added.get("ok")), "skipped": False, "message": "Playwright MCP registration refreshed.", "add": added}
    config = ROOT / ".codex" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    args = '["-y", "@playwright/mcp@latest"' + (', "--headless"' if headless else '') + ']'
    config.write_text('[mcp_servers.playwright]\ncommand = "npx"\nargs = ' + args + '\nstartup_timeout_sec = 30\ntool_timeout_sec = 120\nenabled = true\n', encoding='utf-8')
    return {"ok": bool(action.get("ok")), "codex_mcp_list": listing, "registration": action,
            "project_config": str(config), "headless": headless}


def codex_exec(prompt: str, *, cwd: str | Path, sandbox: str = "read-only", timeout: int = 900, extra_env: dict[str, str] | None = None, model: str = "", phase: str = "generation") -> dict[str, Any]:
    codex = which("codex")
    if not codex:
        return {"ok": False, "message": "Codex CLI not found in PATH. Run setup and codex login first."}
    cmd = [codex, "exec", "--skip-git-repo-check", "--sandbox", sandbox]
    if str(model or "").strip():
        cmd += ["--model", str(model).strip()]
    cmd += ["--json", "-"]
    from .progress import progress
    progress("Codex", f"Starting Codex CLI {phase}", 45 if phase == "generation" else 72, force=True)
    last = {"message": ""}
    def on_line(line: str) -> None:
        msg = _codex_event_summary(line)
        if msg and msg != last["message"]:
            last["message"] = msg
            progress("Codex", msg)
    result = run_streaming(
        cmd, cwd=cwd, input_text=prompt, timeout=timeout, extra_env=extra_env,
        on_stdout_line=on_line, heartbeat_message=f"Codex CLI {phase} is still working", heartbeat_seconds=8,
    )
    progress("Codex", f"Codex CLI {phase} {'completed' if result.get('ok') else 'failed'} in {result.get('elapsed_seconds', '?')}s", 65 if phase == "generation" else 80, force=True)
    return result


def doctor(role: str, framework: str = "") -> dict[str, Any]:
    framework_path = str(Path(framework).expanduser().resolve()) if framework else ""
    checks = {
        "python": {"ok": sys.version_info >= (3, 11), "version": sys.version.split()[0]},
        "node": {"ok": bool(which("node")), "path": which("node")},
        "npm": {"ok": bool(which("npm")), "path": which("npm")},
        "npx": {"ok": bool(which("npx")), "path": which("npx")},
        "codex": codex_status(),
        "playwright_mcp_project_config": {"ok": (ROOT/'.codex'/'config.toml').exists(), "path": str(ROOT/'.codex'/'config.toml')},
        "framework": {"ok": (not framework or Path(framework_path).exists()), "path": framework_path},
    }
    # Codex authentication is recommended but not required for deterministic fallback commands.
    hard = [checks["python"]["ok"], checks["node"]["ok"], checks["npm"]["ok"], checks["npx"]["ok"], checks["framework"]["ok"]]
    return {"ok": all(hard), "role": role, "generated_at": now(), "checks": checks,
            "message": "Environment is ready for deterministic Playwright work; Codex/MCP readiness is reported separately."}
