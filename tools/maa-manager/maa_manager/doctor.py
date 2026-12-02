"""`maa-manager doctor`: check every dependency and say how to fix what is missing."""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

from . import gamedata


def _line(ok: bool | None, title: str, detail: str = "") -> bool:
    mark = {True: "[ OK ]", False: "[缺失]", None: "[提示]"}[ok]
    print(f"{mark} {title}" + (f"：{detail}" if detail else ""))
    return ok is not False


def run(connect: bool = False, fetch: bool = False) -> int:
    from . import native

    good = True
    version = sys.version_info
    good &= _line(version >= (3, 11), "Python", f"{platform.python_version()}（需要 3.11 及以上）")

    folder = Path(os.environ.get("MAA_CORE_DIR", "/Applications/MAA.app/Contents/Frameworks")).expanduser()
    library = folder / native._LIBRARY.get(platform.system().lower(), "libMaaCore.so")
    good &= _line(library.is_file(), "MaaCore 核心库",
                  str(library) if library.is_file() else f"找不到 {library}，请安装 MAA 或设置 MAA_CORE_DIR")
    try:
        good &= _line(True, "MAA 资源目录", str(gamedata.resource_dir()))
    except ValueError as exc:
        good &= _line(False, "MAA 资源目录", str(exc))
    try:
        good &= _line(True, "adb", native._adb())
    except native.MaaError as exc:
        good &= _line(False, "adb", str(exc))

    missing = []
    folder_data = os.environ.get("MAA_GAMEDATA_DIR")
    for name in sorted(gamedata.TABLES):
        base = Path(folder_data).expanduser() if folder_data else gamedata.state_dir() / gamedata.REVISION
        if not (base / f"{name}.json").is_file():
            missing.append(name)
    if missing and fetch:
        for name in missing:
            print(f"       下载 {name} ...", flush=True)
            gamedata.table(name)
        missing = []
    good &= _line(not missing, "官方数据表",
                  "已就绪" if not missing else f"缺少 {len(missing)} 张，运行 maa-manager doctor --fetch 下载"
                                                 "（约 80MB，也会在首次使用时自动下载）")

    has_key = bool(os.environ.get("DEEPSEEK_API_KEY"))
    _line(True if has_key else None, "DEEPSEEK_API_KEY",
          "已设置" if has_key else "未设置：agent、联网搜索、模型选作业不可用；推图、抄作业、养成不受影响")
    _line(None, "状态目录", str(gamedata.state_dir()))
    from . import records

    for name, label in (("box", "干员记录"), ("depot", "仓库记录")):
        stamp = records.scanned_at(name)
        _line(None, label, f"扫描于 {stamp}（{records.age_hours(name)} 小时前，历史 {len(records.snapshots(name))} 次）"
              if stamp else "尚未扫描，运行 maa-manager scan")
    address = os.environ.get("MAA_ADB_ADDRESS", "127.0.0.1:5555")
    _line(None, "模拟器地址", f"{address}，触控模式 {os.environ.get('MAA_TOUCH_MODE', 'maatouch')}")

    if connect:
        try:
            native._session._connect()
            good &= _line(True, "连接模拟器", f"已连接 {address}")
        except Exception as exc:  # noqa: BLE001 - reported to the user
            good &= _line(False, "连接模拟器", f"{exc}。请先启动模拟器和游戏，并检查 MAA_ADB_ADDRESS")
    else:
        _line(None, "连接模拟器", "未检查，运行 maa-manager doctor --connect 测试")

    print("\n全部就绪。" if good else "\n有缺失项，请按提示处理后再运行。")
    return 0 if good else 1
