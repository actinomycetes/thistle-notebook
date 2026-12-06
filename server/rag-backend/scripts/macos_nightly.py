#!/usr/bin/env python3
"""Install and run a local, launchd-managed Thistle backend and nightly sync."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


LAUNCHCTL = "/bin/launchctl"
GIT = "/usr/bin/git"
LABEL = "org.thistle.notebook"
BACKEND = Path("server/rag-backend")


def command(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def health(config):
    token = Path(config["token_file"]).read_text(encoding="utf-8-sig").strip()
    req = Request(config["url"] + "/api/health", headers={"Authorization": f"Bearer {token}"})
    with build_opener(ProxyHandler({})).open(req, timeout=8) as response:
        result = json.load(response)
    if result.get("status") != "ok" or type(result.get("reindexing")) is not bool:
        raise RuntimeError("API did not return a verified health response.")
    return result


def wait_for_health(config, minimum_chunks):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            result = health(config)
            if result.get("indexed_chunks", 0) >= minimum_chunks and not result["reindexing"]:
                return
        except (OSError, ValueError, RuntimeError):
            pass
        time.sleep(2)
    raise RuntimeError("API did not become healthy with its existing index.")


def git(config, *args, **kwargs):
    return subprocess.check_output([GIT, "-C", config["repo"], *args], **kwargs)


def backend_env(config):
    env = {**os.environ, "RAG_ENV_FILE": config["env_file"],
           "PLAYWRIGHT_BROWSERS_PATH": config["browsers"], "PYTHONDONTWRITEBYTECODE": "1",
           "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
           "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    env.pop("LAB_ACCESS_TOKEN", None)
    return env


def _venv_cache_key(config, requirements: Path) -> str:
    py_ver = subprocess.check_output(
        [config["python"], "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
        text=True,
    ).strip()
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    return f"py{py_ver}-{digest}"


def prune_old_artifacts(root: Path, keep_releases: set[Path]) -> None:
    """Remove stale releases and unreferenced venvs while preserving active + rollback releases."""
    keep_resolved = {p.resolve() for p in keep_releases if p.exists()}
    referenced_venvs: set[Path] = set()
    for rel in keep_resolved:
        py_marker = rel / ".python"
        if py_marker.is_file():
            py_path = Path(py_marker.read_text(encoding="utf-8").strip())
            try:
                referenced_venvs.add(py_path.parent.parent.resolve())
                referenced_venvs.add(py_path.parent.parent)
            except OSError:
                pass
    releases_dir = root / "releases"
    if releases_dir.is_dir():
        for entry in releases_dir.iterdir():
            if entry.resolve() not in keep_resolved:
                shutil.rmtree(entry, ignore_errors=True)
    venvs_dir = root / "venvs"
    if venvs_dir.is_dir():
        for entry in venvs_dir.iterdir():
            if entry.is_symlink():
                target = entry.resolve()
                if entry not in referenced_venvs and target not in referenced_venvs:
                    entry.unlink(missing_ok=True)
            elif entry.is_dir() and entry.resolve() not in referenced_venvs:
                shutil.rmtree(entry, ignore_errors=True)


def prepare_release(root, config, revision):
    release = Path(tempfile.mkdtemp(prefix=revision[:12] + "-", dir=root / "releases"))
    created_venv = None
    try:
        archive = git(config, "archive", "--format=tar", revision)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            tar.extractall(release, filter="data")
        requirements = release / BACKEND / "requirements.txt"
        key = _venv_cache_key(config, requirements)
        env_link = root / "venvs" / key
        if not env_link.exists():
            venv = Path(tempfile.mkdtemp(prefix="python-", dir=root / "venvs"))
            created_venv = venv
            command([config["python"], "-m", "venv", str(venv)])
            python = venv / "bin/python"
            command([python, "-m", "pip", "--disable-pip-version-check", "install", "--no-cache-dir", "-r", requirements])
            command([python, "-m", "pip", "check"])
            env_link.symlink_to(venv, target_is_directory=True)
            created_venv = None
        python = env_link / "bin/python"
        env = backend_env(config)
        env.pop("RAG_ENV_FILE", None)
        env.update(LAB_ACCESS_TOKEN="", WIKI_EXPORT_DIR=str(release / "unused-export"),
                   RAG_INDEX_DIR=str(release / "unused-index"))
        command([python, "-m", "unittest", "discover", "-s", "tests", "-q"], cwd=release / BACKEND, env=env)
        (release / ".python").write_text(str(python) + "\n", encoding="utf-8")
        (release / ".revision").write_text(revision + "\n", encoding="ascii")
        return release
    except Exception:
        shutil.rmtree(release, ignore_errors=True)
        if created_venv is not None:
            shutil.rmtree(created_venv, ignore_errors=True)
        raise


def activate(root, release):
    pending = root / (".current-" + release.name)
    pending.symlink_to(release, target_is_directory=True)
    pending.replace(root / "current")


def restart(config):
    command([LAUNCHCTL, "kickstart", "-k", f'{config["domain"]}/{LABEL}.api'])


def nightly(root, config):
    with (root / "nightly.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another nightly job holds the lock.", flush=True)
            return
        try:
            before = health(config)
        except (OSError, ValueError, RuntimeError):
            print("Nightly maintenance deferred because API health is unknown.", flush=True)
            return
        if before["reindexing"] or before["indexed_chunks"] <= 0:
            print("Nightly maintenance deferred while the initial or active index build is pending.", flush=True)
            return

        current = (root / "current").resolve(strict=True)
        previous = current
        deployed = (current / ".revision").read_text().strip()
        try:
            command([GIT, "-C", config["repo"], "fetch", "origin", config["branch"]],
                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            candidate_head = git(config, "rev-parse", "FETCH_HEAD", text=True).strip()
            git(config, "merge-base", "--is-ancestor", deployed, candidate_head)
        except subprocess.CalledProcessError:
            candidate_head = deployed
            print("No verified fast-forward was fetched. Sync will use the current release.", flush=True)
        if candidate_head != deployed:
            try:
                candidate = prepare_release(root, config, candidate_head)
            except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
                print(f"Release preparation failed ({type(exc).__name__}); continuing sync on current release.", flush=True)
                candidate = None
            if candidate is not None:
                try:
                    pre_activate = health(config)
                except (OSError, ValueError, RuntimeError):
                    print("Deployment deferred because API health could not be verified after preparation.", flush=True)
                    return
                if pre_activate["reindexing"]:
                    print("Deployment deferred because an index build started during preparation.", flush=True)
                    return
                activate(root, candidate)
                try:
                    restart(config)
                    wait_for_health(config, before["indexed_chunks"])
                except (OSError, RuntimeError, subprocess.CalledProcessError):
                    activate(root, current)
                    restart(config)
                    wait_for_health(config, before["indexed_chunks"])
                    shutil.rmtree(candidate, ignore_errors=True)
                    raise
                previous = current
                current = candidate
                prune_old_artifacts(root, {current, previous})
        try:
            pre_sync = health(config)
        except (OSError, ValueError, RuntimeError):
            print("Wiki sync deferred because API health is unknown.", flush=True)
            return
        if pre_sync["reindexing"]:
            print("Wiki sync deferred because another reindex is running.", flush=True)
            return
        python = (current / ".python").read_text().strip()
        command([python, "sync_wiki.py"], cwd=current / BACKEND, env=backend_env(config))
        print("Nightly wiki sync and incremental index update completed.", flush=True)


def loopback_port(url):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.username:
        raise ValueError("Service endpoints must use http://127.0.0.1 with an explicit port.")
    return parsed.port


def prepare(args):
    root = args.root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077:
        raise ValueError("The deployment directory must be owner-only.")
    for folder in ("releases", "venvs", "logs", "jobs"):
        (root / folder).mkdir(mode=0o700, exist_ok=True)
    env_file = args.env_file.resolve(strict=True)
    env = {}
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    if env.get("LAB_ACCESS_TOKEN"):
        raise ValueError("Configure LAB_TOKEN_FILE in the owner-only environment file.")
    for key in ("LAB_TOKEN_FILE", "RAG_INDEX_DIR", "AUTH_STATE_FILE", "WIKI_EXPORT_DIR"):
        if not Path(env[key]).is_absolute():
            raise ValueError(f"{key} must be absolute.")
    url, ollama_url = env["RAG_SERVER_URL"].rstrip("/"), env["OLLAMA_BASE_URL"].rstrip("/")
    if loopback_port(url) == loopback_port(ollama_url):
        raise ValueError("API and Ollama must use different loopback ports.")
    config = {"repo": str(args.repo.resolve(strict=True)), "branch": args.branch, "env_file": str(env_file),
              "browsers": str(args.browsers.resolve(strict=True)), "url": url,
              "token_file": env["LAB_TOKEN_FILE"], "domain": f"gui/{os.getuid()}",
              "python": sys.executable}
    config_file = root / "jobs.json"
    if config_file.exists():
        raise FileExistsError("Use a fresh deployment directory for preparation.")
    (root / "controller.py").write_bytes(Path(__file__).read_bytes())
    release = prepare_release(root, config, git(config, "rev-parse", "HEAD", text=True).strip())
    activate(root, release)
    config_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    def plist(suffix, argv, **extra):
        label = f"{LABEL}.{suffix}"
        log = root / "logs" / f"{suffix}.log"
        log.touch(mode=0o600, exist_ok=True)
        payload = {"Label": label, "ProgramArguments": argv, "StandardOutPath": str(log),
                   "StandardErrorPath": str(log), "Umask": 0o077, **extra}
        with (root / "jobs" / f"{label}.plist").open("xb") as output:
            plistlib.dump(payload, output)

    controller = [sys.executable, str(root / "controller.py")]
    plist("api", [*controller, "serve", str(root)], RunAtLoad=True, KeepAlive=True, ThrottleInterval=10)
    plist("nightly", [*controller, "nightly", str(root)], StartCalendarInterval={"Hour": 3, "Minute": 0})
    plist("ollama", [str(args.ollama.resolve(strict=True)), "serve"], RunAtLoad=True, KeepAlive=True,
          ThrottleInterval=10, EnvironmentVariables={"OLLAMA_HOST": f"127.0.0.1:{loopback_port(ollama_url)}",
          "OLLAMA_MODELS": str(args.models.resolve(strict=True)), "OLLAMA_NO_CLOUD": "1", "OLLAMA_NOPRUNE": "1"})
    print(f"Prepared launchd jobs in {root / 'jobs'}.", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    installer = sub.add_parser("prepare", help="Build a release and write launchd files for review.")
    for flag in ("root", "repo", "env-file", "browsers", "ollama", "models"):
        installer.add_argument(f"--{flag}", type=Path, required=True)
    installer.add_argument("--branch", default="main")
    for action in ("serve", "nightly"):
        sub.add_parser(action).add_argument("root", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args)
        return
    root = args.root.resolve(strict=True)
    config = json.loads((root / "jobs.json").read_text())
    if args.action == "nightly":
        nightly(root, config)
        return
    release = (root / "current").resolve(strict=True)
    python = (release / ".python").read_text().strip()
    os.chdir(release / BACKEND)
    os.execve(python, [python, "-m", "uvicorn", "rag_server:app", "--host", "127.0.0.1",
                      "--port", str(loopback_port(config["url"]))], backend_env(config))


if __name__ == "__main__":
    main()
