"""One-command launcher for all three AI Tech Consultant services."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_env() -> dict[str, str]:
    env = os.environ.copy()
    env_file = ROOT / ".env"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def _wait_for_health(url: str, label: str, timeout_sec: float = 20.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    print(f"  [ok] {label} -> {url}")
                    return True
        except Exception:
            time.sleep(0.4)
    print(f"  [warn] {label} did not respond within {timeout_sec}s")
    return False


def main() -> int:
    env = _load_env()
    kb_port = env.get("KB_PORT", "8001")
    inbox_port = env.get("INBOX_PORT", "3000")
    scope_port = env.get("SCOPE_PORT", "8002")

    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"

    procs: list[tuple[str, subprocess.Popen]] = []
    try:
        print("Starting AI Tech Consultant services...")
        p1 = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                kb_port,
            ],
            cwd=str(ROOT / "task1-knowledge-brain"),
            env=env,
        )
        procs.append(("Task 1 Knowledge Brain", p1))

        p2 = subprocess.Popen(
            [npm_cmd, "start"],
            cwd=str(ROOT / "task2-inbox-agent"),
            env=env,
        )
        procs.append(("Task 2 Inbox Agent", p2))

        p3 = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                scope_port,
            ],
            cwd=str(ROOT / "task3-meeting-to-scope"),
            env=env,
        )
        procs.append(("Task 3 Meeting to Scope", p3))

        _wait_for_health(f"http://127.0.0.1:{kb_port}/health", "Knowledge Brain")
        _wait_for_health(f"http://127.0.0.1:{inbox_port}/health", "Inbox Agent")
        _wait_for_health(f"http://127.0.0.1:{scope_port}/health", "Meeting to Scope")

        print("\nOpen the UIs:")
        print(f"  Knowledge Chat : http://127.0.0.1:{kb_port}")
        print(f"  Inbox Review   : http://127.0.0.1:{inbox_port}")
        print(f"  Scope Builder  : http://127.0.0.1:{scope_port}")
        print("\nPress Ctrl+C to stop all services.")

        while True:
            for name, proc in procs:
                if proc.poll() is not None:
                    print(f"{name} exited with code {proc.returncode}")
                    return proc.returncode or 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nStopping services...")
    finally:
        for _, proc in procs:
            if proc.poll() is None:
                if os.name == "nt":
                    proc.terminate()
                else:
                    proc.send_signal(signal.SIGTERM)
        for _, proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
