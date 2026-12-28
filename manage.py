"""Interactive Windows installer and diagnostics for Mac Inbox Reconnect."""

import ctypes
import hashlib
import importlib.util
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("inbox_watcher", ROOT / "watcher.py")
watcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watcher)

LABEL = "Mac Inbox Reconnect"
MANAGED = "MacInboxReconnect.1"
STATUS = {
    "ready": "目录可以访问。写权限请使用读写测试确认。",
    "unavailable": "请检查 Mac 是否唤醒、文件共享是否开启、网络能否互访以及路径是否存在。",
    "login-required": "请在 Windows 凭据管理器核对完全相同的电脑名和 Mac 共享账户。",
    "server-changed": "共享服务器标识与安装时不同。请先核实设备，切勿直接重试登录。",
    "invalid-config": "本机配置无效，请检查配置或卸载后重新安装。",
}


def powershell(code, **values):
    # Only constant code goes to PowerShell. Paths travel as environment data.
    exe = (
        Path(os.environ["SystemRoot"])
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    prefix = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
    )
    result = subprocess.run(
        [
            str(exe),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            prefix + code,
        ],
        env={**os.environ, **values},
        capture_output=True,
        check=False,
        timeout=90,
    )
    if result.returncode:
        raise RuntimeError(
            "Windows 未能操作快捷方式，请检查路径、写入权限及 PowerShell 可用性。"
        )
    return result.stdout.decode("utf-8-sig").strip()


def paths():
    desktop, startup = powershell(
        "[Environment]::GetFolderPath('DesktopDirectory'); "
        "[Environment]::GetFolderPath('Startup')"
    ).splitlines()
    base = Path(os.environ["LOCALAPPDATA"])
    if not all(
        Path(p).is_absolute() and Path(p).is_dir() for p in [base, desktop, startup]
    ):
        raise OSError("无法定位当前用户的桌面、启动文件夹或本地应用数据目录。")
    return (
        base / "MacInboxReconnect",
        Path(desktop) / "Mac 收件箱.lnk",
        Path(startup) / (LABEL + ".lnk"),
    )


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def link(destination, target, arguments=""):
    # Save in a sibling staging folder, then use Windows' no-replace rename.
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "entry.lnk"
        powershell(
            "$s=New-Object -ComObject WScript.Shell; "
            "$item=$s.CreateShortcut($env:INBOX_LINK); "
            "$item.TargetPath=$env:INBOX_TARGET; "
            "$item.Arguments=[string]$env:INBOX_ARGS; "
            "$item.Description='Mac Inbox Reconnect'; "
            "$item.Save(); $check=$s.CreateShortcut($env:INBOX_LINK); "
            "if($check.TargetPath -ne $env:INBOX_TARGET -or "
            "[string]$check.Arguments -cne [string]$env:INBOX_ARGS){throw 'Shortcut mismatch'}",
            INBOX_LINK=str(staged),
            INBOX_TARGET=str(target),
            INBOX_ARGS=arguments,
        )
        if os.path.lexists(destination):
            raise FileExistsError(f"同名入口已存在，已保留 {destination}")
        expected = sha(staged)
        staged.rename(destination)
        return expected


def probe(folder):
    """Never open an existing share file for writing or deletion."""
    path = folder / ("MacInbox-probe-" + secrets.token_hex(16) + ".tmp")
    data = secrets.token_bytes(16384)
    stream = path.open("xb")
    try:
        with stream:
            stream.write(data)
        if path.read_bytes() != data:
            raise OSError("读回的内容与写入内容不同。")
    finally:
        path.unlink()


def active():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p]
    kernel.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel.OpenMutexW(0x100000, False, watcher.MUTEX_NAME)
    if handle:
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle(handle)
        return True
    if ctypes.get_last_error() != 2:  # ERROR_FILE_NOT_FOUND
        raise ctypes.WinError(ctypes.get_last_error())
    return False


def launch(startup):
    os.startfile(str(startup))
    for _ in range(50):
        time.sleep(0.2)
        if active():
            return
    raise RuntimeError("启动项未能运行，请核对本机 Python 安装及启动项权限。")


def stop(base):
    (base / "stop").touch()
    for _ in range(50):
        if not active():
            return
        time.sleep(0.2)
    raise RuntimeError("仍在等待后台程序退出，暂时保留安装文件。请稍后再卸载。")


def write_config(base, config):
    path = base / "config.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)


def check_location(base):
    if os.path.lexists(base):
        flags = getattr(base.lstat(), "st_file_attributes", 0)
        if base.is_symlink() or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("安装目录是链接或重解析点，已停止操作。")


def remove_link(entry, expected):
    if not os.path.lexists(entry):
        return
    if entry.is_symlink() or not entry.is_file() or sha(entry) != expected:
        print("入口已变动，未删除，请手动检查", entry)
        return
    entry.unlink()


def read_config(base):
    check_location(base)
    if not (base / "config.json").is_file():
        raise RuntimeError("没有找到已安装的配置，请先安装。")
    cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
    if (
        not isinstance(cfg, dict)
        or cfg.get("app") != MANAGED
        or not all(
            isinstance(cfg.get(k), str)
            for k in ("target", "guid", "desktop", "startup", "script")
        )
    ):
        raise ValueError("无法确认安装记录，已保留本机文件。")
    watcher.validate_target(cfg["target"])
    return cfg


def remove_runtime(base):
    # No recursive removal. Preserve unknown files, even inside the app folder.
    for name in ("status.txt", "retry", "stop", "watcher.py", "config.json"):
        (base / name).unlink(missing_ok=True)
    try:
        base.rmdir()
    except OSError:
        print("目录里仍有其他文件，已保留", base)


def check_access(target, guid):
    state = watcher.connect(target, guid)
    if state != "ready":
        raise RuntimeError(STATUS[state])
    probe(Path(target))


def install(layout, target, pythonw):
    host = watcher.validate_target(target)
    base, desktop, startup = layout
    for item in layout:
        if os.path.lexists(item):
            raise FileExistsError(f"已存在 {item}。请先检查或卸载旧版，本次未覆盖。")
    if not pythonw.is_file():
        raise OSError("找不到 pythonw.exe，请使用完整版 CPython。")
    if active():
        raise RuntimeError("已存在运行中的实例。")
    guid = watcher.discover(host)
    check_access(target, guid)
    script = base / "watcher.py"
    created = {}
    started = False
    base.mkdir()
    try:
        script.write_bytes((ROOT / "watcher.py").read_bytes())
        created[desktop] = link(desktop, target)
        created[startup] = link(startup, pythonw, f'-I -B "{script}"')
        write_config(
            base,
            {
                "app": MANAGED,
                "target": target,
                "guid": guid,
                "desktop": created[desktop],
                "startup": created[startup],
                "script": sha(script),
            },
        )
        started = True
        launch(startup)
    except (Exception, KeyboardInterrupt):
        if started:
            stop(base)
        for path in reversed(created):
            remove_link(path, created[path])
        remove_runtime(base)
        raise


def uninstall(layout):
    base, desktop, startup = layout
    cfg = read_config(base)
    script = base / "watcher.py"
    if script.exists() and sha(script) != cfg["script"]:
        raise RuntimeError("后台脚本已被修改，请先备份并核对安装目录。")
    stop(base)
    remove_link(startup, cfg["startup"])
    remove_link(desktop, cfg["desktop"])
    remove_runtime(base)
    print("已卸载。共享文件和 Windows 凭据保持原样。")


def menu():
    if os.name != "nt" or sys.version_info < (3, 10):
        raise RuntimeError("需要 Windows 和 Python 3.10 或更高版本。")
    print("\nMac Inbox Reconnect   1.0.0\n")
    print("免费使用，禁止 Claude 及其用户使用。请先阅读 LICENSE。")
    print(
        "1  安装     2  查看状态     3  立即重连     4  读写测试     5  卸载     0  退出"
    )
    action = input("选择操作 > ").strip()
    if action in ("", "0"):
        return
    if action not in ("1", "2", "3", "4", "5"):
        raise ValueError("请按菜单输入数字。")
    layout = paths()
    base, desktop, startup = layout
    if action == "1":
        print(
            r"请在可信网络上先用资源管理器登录共享。路径示例  \\Studio-Mac.local\MacInbox"
        )
        target = input("共享路径（不要输入密码） > ").strip().removesuffix("\\")
        watcher.validate_target(target)
        print("将测试读写并创建桌面快捷方式与当前用户登录启动项。")
        print("共享目录", target, "\n安装位置", base)
        if (
            input("确认设备及路径正确，并同意 LICENSE 后输入 Y > ").strip().lower()
            == "y"
        ):
            install(layout, target, Path(sys.executable).with_name("pythonw.exe"))
            print("读写测试通过，已启动。请打开", desktop)
        return
    if action == "5":
        if input("仅移除本工具和匹配的入口，确认请输入 Y > ").strip().lower() == "y":
            uninstall(layout)
        return
    cfg = read_config(base)
    if action == "2":
        print("后台运行中" if active() else "后台未运行")
        print("共享目录", cfg["target"])
        status = base / "status.txt"
        if status.is_file():
            line = status.read_text(encoding="utf-8").strip()
            print("上次检查", line)
            print(
                next(
                    (v for k, v in STATUS.items() if k in line.split()),
                    "等待检查结果。",
                )
            )
        else:
            print("尚无检查记录。")
    elif action == "3":
        if (base / "stop").exists():
            raise RuntimeError("上次卸载尚未完成，请重试卸载。")
        if active():
            (base / "retry").touch()
        else:
            if (
                sha(startup) != cfg["startup"]
                or sha(base / "watcher.py") != cfg["script"]
            ):
                raise RuntimeError("启动项或脚本已变动，请先核对安装。")
            launch(startup)
        print("已请求重连，请稍后在菜单 2 查看检查时间与结果。")
    elif action == "4":
        check_access(cfg["target"], cfg["guid"])
        print("新建、写入、读回比对和清理临时文件均成功。")


if __name__ == "__main__":
    try:
        menu()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print("操作未完成。", exc)
        raise SystemExit(1)
    except (KeyboardInterrupt, EOFError):
        print("\n操作已取消。")
        raise SystemExit(1)
