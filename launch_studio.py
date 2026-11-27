"""Windows desktop launcher: reuse, safely restart after code changes, open browser.

Only processes whose absolute backend script AND data directory match this
installation can be stopped. No API credentials are read by the launcher.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import msvcrt
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
import winreg
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NO_WINDOW = subprocess.CREATE_NO_WINDOW
_children: dict[int, subprocess.Popen] = {}


class LauncherError(RuntimeError):
    pass


def powershell(script: str) -> str:
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    prefix = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); $ErrorActionPreference = 'Stop'; "
    result = subprocess.run(
        [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prefix + script],
        capture_output=True, encoding="utf-8", errors="replace", timeout=20,
        creationflags=NO_WINDOW,
    )
    if result.returncode:
        raise LauncherError("无法查询或管理本机后台进程；未强行关闭其他程序。")
    return result.stdout.strip()


def inspect_listener(port: int) -> dict | None:
    return json.loads(powershell(
        f"$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort {int(port)} "
        "-State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; "
        "if (-not $listener) { 'null'; exit 0 }; "
        "$p = Get-CimInstance -Namespace root/cimv2 -ClassName Win32_Process -Filter ('ProcessId=' + $listener.OwningProcess); "
        "if (-not $p) { throw 'Listener exists but owner identity is unavailable' }; "
        "[pscustomobject]@{pid=$p.ProcessId; command_line=$p.CommandLine; executable=$p.ExecutablePath; "
        "created_ms=([DateTimeOffset]$p.CreationDate).ToUnixTimeMilliseconds()} | ConvertTo-Json -Compress"
    ))


def split_command_line(command: str) -> list[str]:
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    count = ctypes.c_int()
    pointer = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not pointer:
        return []
    try:
        return [pointer[i] for i in range(count.value)]
    finally:
        kernel.LocalFree(ctypes.cast(pointer, ctypes.c_void_p))


def frontend_browser() -> Path | None:
    # URL 关联可能返回成功却不创建窗口；已知浏览器直接以新窗口参数启动。
    known = {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "vivaldi.exe"}
    try:
        choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
            progid = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r"\shell\open\command") as key:
            command = winreg.QueryValueEx(key, None)[0]
        args = split_command_line(os.path.expandvars(command))
        if args:
            browser = Path(args[0])
            if browser.is_absolute() and browser.name.lower() in known and browser.is_file():
                return browser
    except (OSError, ValueError, TypeError):
        pass
    return None


def open_frontend(url: str) -> None:
    browser = frontend_browser()
    if browser is not None:
        try:
            # 浏览器不能继承 EXE 重定向的管道，以免拖住启动器退出。
            process = subprocess.Popen(
                [str(browser), "--new-window", url], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
            )
            try:
                if process.wait(timeout=1) == 0:
                    return  # 已有浏览器通过自身单实例机制接收打开请求。
            except subprocess.TimeoutExpired:
                return  # 新浏览器仍在运行。
        except OSError:
            pass
    # 未识别的浏览器仍走系统默认协议，不更改默认浏览器。
    if not webbrowser.open(url, new=1):
        raise LauncherError("后台已启动，但未能自动打开浏览器。请手动打开：" + url)


def owned_process(info: dict, root: Path, data_dir: Path, port: int) -> bool:
    args = split_command_line(info.get("command_line") or "")
    if len(args) < 2 or not Path(args[1]).is_absolute():
        return False
    try:
        executable = Path(info.get("executable") or "")
        if executable.name.lower() not in {"python.exe", "pythonw.exe"} or executable.resolve() != Path(args[0]).resolve():
            return False
        if Path(args[1]).resolve() != (root / "run_backend.py").resolve():
            return False
        if any(args.count(name) != 1 for name in ("--host", "--port", "--data-dir")):
            return False
        values = {name: args[args.index(name) + 1] for name in ("--host", "--port", "--data-dir")}
        return (
            values["--host"] == "127.0.0.1"
            and int(values["--port"]) == port
            and Path(values["--data-dir"]).is_absolute()
            and Path(values["--data-dir"]).resolve() == data_dir.resolve()
        )
    except (ValueError, IndexError, OSError):
        return False


def stop_owned_process(info: dict, root: Path, data_dir: Path, port: int) -> None:
    if not owned_process(info, root, data_dir, port):
        raise LauncherError("无法确认占用端口的进程属于本软件，已保留该进程。")
    pid, created = int(info["pid"]), int(info["created_ms"])
    command = str(info["command_line"]).replace("'", "''")
    # Recheck PID birth time, full command line, and port immediately before stopping.
    powershell(
        f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; "
        "if (-not $p) { exit 0 }; "
        f"if (([DateTimeOffset]$p.CreationDate).ToUnixTimeMilliseconds() -ne {created} "
        f"-or $p.CommandLine -cne '{command}') {{ throw 'Process identity changed' }}; "
        f"$listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort {port} "
        "-State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; "
        f"if (-not $listener -or $listener.OwningProcess -ne {pid}) {{ throw 'Listener changed' }}; "
        f"Stop-Process -Id {pid} -ErrorAction Stop"
    )
    child = _children.pop(pid, None)
    if child is not None:
        child.wait(timeout=5)


def backend_signature(root: Path) -> tuple[str, float]:
    files = [root / "run_backend.py"]
    files += sorted((root / "novel_studio").rglob("*.py"))
    files += sorted((root / "vendor").rglob("*.py"))
    digest = hashlib.sha256()
    newest = 0.0
    for source in files:
        digest.update(source.relative_to(root).as_posix().encode("utf-8"))
        digest.update(source.read_bytes())
        newest = max(newest, source.stat().st_mtime)
    return digest.hexdigest(), newest


def probe(url: str) -> tuple[int, dict]:
    # Never route local health checks through a configured external HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=2) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        return code, {}
    except (OSError, ValueError, urllib.error.URLError):
        return 0, {}


@contextmanager
def launch_lock(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / ".launcher.lock").open("a+b", buffering=0) as handle:
        deadline = time.monotonic() + 35
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise LauncherError("另一个启动器正在启动软件，请稍等后再试。")
                time.sleep(.2)
        try:
            # Windows 可锁定 EOF 之后的字节；必须先拿锁再初始化，避免另一个
            # 启动器已锁住首字节时，缓冲 flush 才写入同一字节而被拒绝。
            if handle.seek(0, 2) == 0:
                handle.write(b"1")
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def confirm_restart() -> bool:
    return ctypes.windll.user32.MessageBoxW(
        None,
        "检测到后台代码更新或接口未就绪。\n请先保存网页中未保存的正文。\n\n"
        "现在重启本软件后台并打开新版吗？\n已保存的作品和 API 设置不会被删除。",
        "小说工作台 · 更新后台", 0x24,
    ) == 6


def ensure_running(*, root: Path = ROOT, data_dir: Path, port: int = 8765,
                   restart: bool = False, confirm=confirm_restart) -> dict:
    root, data_dir = root.resolve(), data_dir.resolve()
    if not 1 <= port <= 65535:
        raise LauncherError("端口必须在 1 到 65535 之间。")
    if not (root / "web/dist/index.html").is_file():
        raise LauncherError("缺少前端构建文件 web/dist/index.html，请先完成前端构建。")
    url = f"http://127.0.0.1:{port}"
    state_path = data_dir / "launcher-state.json"
    signature, newest_source = backend_signature(root)
    with launch_lock(data_dir):
        state = {}
        try:
            state = json.loads(state_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
        # 普通打开可凭本次后台随机标识安全复用；进程不可见不等于端口空闲。
        # 该标识只证明命中了本次启动，不授予终止进程或绕过更新确认的权限。
        instance_id = state.get('instance_id')
        if (not restart and isinstance(instance_id, str) and len(instance_id) == 32
                and state.get('signature') == signature and state.get('url') == url
                and state.get('data_dir') == str(data_dir)):
            status, identity = probe(url + '/api/launcher-instance')
            if (status == 200 and identity.get('instance_id') == instance_id
                    and identity.get('pid') == state.get('pid')
                    and probe(url + '/api/health')[0] == 200
                    and probe(url + '/api/settings/ai/models')[0] == 405):
                return state
        info = inspect_listener(port)
        if info:
            if not owned_process(info, root, data_dir, port):
                raise LauncherError(f"端口 {port} 已被其他程序或未受本启动器管理的后台占用。\n"
                                    "未关闭任何不明进程；请确认并关闭旧后台后重试。")
            state = {}
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            if state.get("pid") == info["pid"] and state.get("created_ms") == info["created_ms"]:
                changed = state.get("signature") != signature
            else:
                changed = newest_source > info["created_ms"] / 1000 + 1
            status, health = probe(url + "/api/health")
            models_status, _ = probe(url + "/api/settings/ai/models")
            ready = status == 200 and health.get("ok") is True and models_status == 405
            if restart or changed or not ready:
                if not restart and not confirm():
                    raise LauncherError("已取消重启，旧后台和作品保持原状。保存正文后可再次双击启动器。")
                stop_owned_process(info, root, data_dir, port)
                info = None
        if not info:
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
            out_path = data_dir / f"launcher-{stamp}.out.log"
            err_path = data_dir / f"launcher-{stamp}.err.log"
            with out_path.open("wb") as stdout, err_path.open("wb") as stderr:
                child = subprocess.Popen(
                    [sys.executable, str(root / "run_backend.py"), "--host", "127.0.0.1",
                     "--port", str(port), "--data-dir", str(data_dir)],
                    cwd=root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    env={**os.environ, "PYTHONUTF8": "1"}, creationflags=NO_WINDOW,
                )
                _children[child.pid] = child
            deadline = time.monotonic() + 25
            started = None
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise LauncherError(f"后台启动失败，请查看日志：\n{err_path}")
                try:
                    started = json.loads(out_path.read_text(encoding="utf-8").splitlines()[0])
                except (OSError, ValueError, IndexError):
                    time.sleep(.15)
                    continue
                if started.get("pid") != child.pid or started.get("port") != port:
                    child.terminate()  # Only the child this invocation just created.
                    child.wait(timeout=5)
                    raise LauncherError("启动期间端口被占用；未关闭占用程序，请稍后重试。")
                if probe(url + "/api/health")[0] == 200:
                    break
                time.sleep(.15)
            else:
                child.terminate()
                child.wait(timeout=5)
                raise LauncherError(f"后台启动超时，请查看日志：\n{err_path}")
            info = inspect_listener(port)
            if not info or info["pid"] != child.pid or not owned_process(info, root, data_dir, port):
                raise LauncherError("无法确认新后台的身份，未打开未知服务。")
        state = {"pid": info["pid"], "created_ms": info["created_ms"],
                 "signature": signature, "url": url, "data_dir": str(data_dir)}
        status, identity = probe(url + '/api/launcher-instance')
        if status == 200 and identity.get('pid') == info['pid']:
            token = identity.get('instance_id')
            if isinstance(token, str) and len(token) == 32:
                state['instance_id'] = token
        temp_path = state_path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(state_path)
        return state


def main() -> int:
    parser = argparse.ArgumentParser(description="一键打开小说工作台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("NOVEL_STUDIO_DATA_DIR", ROOT / "data")))
    parser.add_argument("--no-browser", action="store_true", help="只启动/检查后台，不打开浏览器")
    parser.add_argument("--restart", action="store_true", help="明确要求重启已核实属于本软件的后台")
    args = parser.parse_args()
    try:
        result = ensure_running(data_dir=args.data_dir, port=args.port, restart=args.restart)
        if not args.no_browser:
            open_frontend(result["url"])
        print(json.dumps({"ok": True, "pid": result["pid"], "url": result["url"]}, ensure_ascii=False))
        return 0
    except Exception as error:
        message = str(error) if isinstance(error, LauncherError) else "启动器遇到错误，请确认 Python、目录和端口可用。"
        print(message, file=sys.stderr)
        if not args.no_browser:
            ctypes.windll.user32.MessageBoxW(None, message, "小说工作台 · 无法启动", 0x10)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
