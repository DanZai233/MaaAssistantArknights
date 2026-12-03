"""Run one MaaCore task synchronously and return its structured callbacks.

The connection is configured with environment variables so the CLI, the MCP
server and tests share the same behaviour:

* ``MAA_CORE_DIR``: folder containing libMaaCore (default: the macOS MAA.app).
* ``MAA_RESOURCE_DIR``: the ``resource`` folder (see :mod:`gamedata`).
* ``MAA_INCREMENTAL_DIR``: optional hot-update resource folder.
* ``MAA_ADB_PATH``: adb executable (default: auto-detected).
* ``MAA_ADB_ADDRESS``: device serial (default ``127.0.0.1:5555``).
* ``MAA_CONNECT_CONFIG``: MaaCore connection preset (default ``General``).
* ``MAA_TOUCH_MODE``: ``minitouch`` / ``maatouch`` / ``adb`` (default ``maatouch``).
"""

from __future__ import annotations

import atexit
import ctypes
import json
import os
import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import gamedata

_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_int32, ctypes.c_char_p, ctypes.c_void_p)
_LIBRARY = {"darwin": "libMaaCore.dylib", "linux": "libMaaCore.so", "windows": "MaaCore.dll"}
_TOUCH_MODE_KEY = 2

# AsstMsg values, see src/MaaCore/Common/AsstMsg.h
ALL_TASKS_COMPLETED = 3
TASK_CHAIN_ERROR = 10000
TASK_CHAIN_COMPLETED = 10002
TASK_CHAIN_STOPPED = 10004
SUB_TASK_ERROR = 20000
SUB_TASK_START = 20001
SUB_TASK_EXTRA_INFO = 20003

# Fight reaches these steps once the stage detail page of the requested stage is open.
STAGE_DETAIL_STEPS = frozenset({"UsePrts", "UsePrts-StageSN", "StartButton1", "BattleStartPre"})
# Story-only stages have no deploy button; stop once navigation confirms the stage name.
STORY_STEPS = frozenset({"ClickedCorrectStage", "BattleStartPlot"})
# Steps that only appear when sanity runs out (potion page, Originite page or their dialogs).
SANITY_STEPS = ("UseMedicine", "MedicineConfirm", "UseStone", "StoneConfirm", "NoStone", "CloseStonePage")

TIMEOUTS = {"OperBox": 900, "Depot": 600, "Fight": 3600, "Copilot": 3600, "OperProgress": 3600}
TASKS = frozenset(TIMEOUTS) | {"StartUp", "CloseDown", "Custom"}


class MaaError(RuntimeError):
    pass


def _adb() -> str:
    if path := os.environ.get("MAA_ADB_PATH"):
        return path
    for candidate in (
        "/Applications/BlueStacks.app/Contents/MacOS/hd-adb",
        "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb",
    ):
        if Path(candidate).is_file():
            return candidate
    if found := shutil.which("adb"):
        return found
    raise MaaError("adb not found; set MAA_ADB_PATH")


class _Session:
    """One MaaCore instance. MaaCore runs one task chain at a time."""

    def __init__(self):
        self._lib = None
        self._handle = None
        self._callback = _CALLBACK(self._on_message)
        self._events: list[tuple[int, dict]] = []
        self._changed = threading.Condition()

    def _on_message(self, msg, details, _arg):
        try:
            payload = json.loads(details.decode("utf-8", "replace")) if details else {}
        except ValueError:
            payload = {}
        with self._changed:
            self._events.append((int(msg), payload))
            self._changed.notify_all()

    def _load(self):
        if self._lib is not None:
            return
        system = platform.system().lower()
        default = "/Applications/MAA.app/Contents/Frameworks"
        folder = Path(os.environ.get("MAA_CORE_DIR", default)).expanduser()
        library = folder / _LIBRARY.get(system, "libMaaCore.so")
        if not library.is_file():
            raise MaaError(f"MaaCore library not found: {library}; set MAA_CORE_DIR")
        loader = ctypes.WinDLL if system == "windows" else ctypes.CDLL  # type: ignore[attr-defined]
        lib = loader(str(library))
        signatures = {
            "AsstSetUserDir": ([ctypes.c_char_p], ctypes.c_bool),
            "AsstLoadResource": ([ctypes.c_char_p], ctypes.c_bool),
            "AsstCreateEx": ([_CALLBACK, ctypes.c_void_p], ctypes.c_void_p),
            "AsstDestroy": ([ctypes.c_void_p], None),
            "AsstSetInstanceOption": (
                [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p],
                ctypes.c_bool,
            ),
            "AsstConnect": ([ctypes.c_void_p] + [ctypes.c_char_p] * 3, ctypes.c_bool),
            "AsstConnected": ([ctypes.c_void_p], ctypes.c_bool),
            "AsstAppendTask": (
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p],
                ctypes.c_int32,
            ),
            "AsstStart": ([ctypes.c_void_p], ctypes.c_bool),
            "AsstStop": ([ctypes.c_void_p], ctypes.c_bool),
            "AsstRunning": ([ctypes.c_void_p], ctypes.c_bool),
            "AsstAsyncScreencap": ([ctypes.c_void_p, ctypes.c_bool], ctypes.c_int32),
            "AsstBackToHome": ([ctypes.c_void_p], ctypes.c_bool),
            "AsstGetImageBgr": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64], ctypes.c_uint64),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(lib, name)
            function.argtypes, function.restype = arguments, result
        # MaaCore writes logs and debug images under the user dir; app bundles are read-only.
        user = gamedata.state_dir() / "maacore"
        user.mkdir(parents=True, exist_ok=True)
        if not lib.AsstSetUserDir(str(user).encode()):
            raise MaaError(f"AsstSetUserDir failed: {user}")
        root = gamedata.resource_dir().parent
        if not lib.AsstLoadResource(str(root).encode()):
            raise MaaError(f"AsstLoadResource failed: {root}")
        overlay = Path(__file__).with_name("overlay")
        if not lib.AsstLoadResource(str(overlay).encode()):
            raise MaaError(f"AsstLoadResource failed: {overlay}")
        extra = os.environ.get("MAA_INCREMENTAL_DIR")
        if extra and not lib.AsstLoadResource(str(Path(extra).expanduser()).encode()):
            raise MaaError(f"AsstLoadResource failed for {extra}")
        self._lib = lib

    def _connect(self):
        self._load()
        if self._handle is None:
            self._handle = self._lib.AsstCreateEx(self._callback, None)
            if not self._handle:
                raise MaaError("AsstCreateEx failed")
            mode = os.environ.get("MAA_TOUCH_MODE", "maatouch")
            if not self._lib.AsstSetInstanceOption(self._handle, _TOUCH_MODE_KEY, mode.encode()):
                raise MaaError(f"Unsupported touch mode: {mode}")
        if self._lib.AsstConnected(self._handle):
            return
        address = os.environ.get("MAA_ADB_ADDRESS", "127.0.0.1:5555")
        config = os.environ.get("MAA_CONNECT_CONFIG", "General")
        connected = self._lib.AsstConnect(
            self._handle, _adb().encode(), address.encode(), config.encode()
        )
        if not connected:
            raise MaaError(f"Cannot connect to {address}; start the emulator or set MAA_ADB_ADDRESS")

    def _wait_idle(self, timeout: float = 30) -> bool:
        # AllTasksCompleted is delivered slightly before MaaCore clears its running flag.
        deadline = time.monotonic() + timeout
        while self._lib.AsstRunning(self._handle):
            if time.monotonic() > deadline:
                return False
            time.sleep(0.2)
        return True

    def back_to_home(self) -> None:
        """Return to the game home screen with MAA's StartUp task: it starts the game if it is
        closed and dismisses result screens, announcements and dialogs. (AsstBackToHome keeps
        pressing Back and can quit the game, so it is not used.)"""
        client = os.environ.get("MAA_CLIENT_TYPE", "Official")
        self.run("StartUp", {"client_type": client, "start_game": True}, 600)

    def tap(self, x: int, y: int) -> None:
        """Tap a point given in 1280x720 coordinates through adb (device resolution aware)."""
        _, width, height = self.capture()
        address = os.environ.get("MAA_ADB_ADDRESS", "127.0.0.1:5555")
        sx, sy = self._device_size or (width, height)
        subprocess.run([_adb(), "-s", address, "shell", "input", "tap",
                        str(int(x * sx / 1280)), str(int(y * sy / 720))], timeout=20, check=False)

    _device_size: tuple[int, int] | None = None

    def device_size(self) -> tuple[int, int]:
        if self._device_size is None:
            address = os.environ.get("MAA_ADB_ADDRESS", "127.0.0.1:5555")
            out = subprocess.run([_adb(), "-s", address, "shell", "wm", "size"], capture_output=True,
                                 text=True, timeout=20).stdout
            numbers = [int(n) for n in out.split(":")[-1].strip().split("x")] if "x" in out else [1280, 720]
            self._device_size = (max(numbers), min(numbers))  # the game runs in landscape
        return self._device_size

    def capture(self) -> tuple[bytes, int, int]:
        """Fresh screenshot as raw BGR bytes plus width and height."""
        self._connect()
        self._lib.AsstAsyncScreencap(self._handle, True)
        size = 3840 * 2160 * 3
        buffer = ctypes.create_string_buffer(size)
        got = int(self._lib.AsstGetImageBgr(self._handle, buffer, size))
        if got <= 0 or got >= size:
            raise MaaError("Screenshot failed")
        height = int(round((got / 3 * 9 / 16) ** 0.5))
        return buffer.raw[:got], got // 3 // height, height

    def run(self, task: str, params: dict, timeout: float, stop_on: frozenset[str] = frozenset()) -> dict:
        """Run one task chain. With ``stop_on``, stop as soon as one of those steps starts."""
        self._connect()
        if not self._wait_idle():
            raise MaaError("MaaCore is already running a task")
        with self._changed:
            self._events.clear()
        body = json.dumps(params, ensure_ascii=False).encode()
        if not self._lib.AsstAppendTask(self._handle, task.encode(), body):
            raise MaaError(f"MaaCore rejected {task} parameters: {params}")
        if not self._lib.AsstStart(self._handle):
            raise MaaError("AsstStart failed")
        deadline = time.monotonic() + timeout
        reached = None
        with self._changed:
            while not any(msg == ALL_TASKS_COMPLETED for msg, _ in self._events):
                reached = next((step for step in _steps(self._events) if step in stop_on), None)
                left = deadline - time.monotonic()
                if reached or left <= 0:
                    break
                self._changed.wait(min(left, 1))
            events = list(self._events)
        result = summarize(task, events)
        if reached:
            self._halt()
            result.update(status="reached", reached=reached)
        elif not any(msg == ALL_TASKS_COMPLETED for msg, _ in events):
            self._halt()
            result["status"] = "timeout"
        else:
            self._wait_idle(10)
        return result

    def _halt(self):
        self._lib.AsstStop(self._handle)
        for _ in range(60):
            if not self._lib.AsstRunning(self._handle):
                return
            time.sleep(0.5)

    def close(self):
        if self._handle is not None:
            self._lib.AsstStop(self._handle)
            self._lib.AsstDestroy(self._handle)
            self._handle = None


def _steps(events) -> list[str]:
    """Names of pipeline steps (ProcessTask) that started, in order."""
    return [payload.get("details", {}).get("task", "") for msg, payload in events
            if msg == SUB_TASK_START and payload.get("subtask") == "ProcessTask"]


def battle_outcome(steps: list[str]) -> str:
    """Read the Copilot result from the pipeline: three stars, defeat, or cleared below three stars."""
    if any("StageDrops-Stars" in s for s in steps):
        return "three_stars"
    if any("FightMissionFailed" in s for s in steps):
        return "failed"
    if any("EndOfAction" in s for s in steps):
        return "not_three_stars"
    if sanity_prompted(steps):
        return "out_of_sanity"
    return "unknown"


def sanity_prompted(steps: list[str]) -> bool:
    return any(s.split("@")[-1].startswith(SANITY_STEPS) or s.startswith(SANITY_STEPS) for s in steps)


def potions_used(steps: list[str]) -> int:
    return sum(1 for s in steps if s.split("@")[-1] == "MedicineConfirm")


def summarize(task: str, events: list[tuple[int, dict]]) -> dict:
    """Reduce MaaCore callbacks to a status, task specific data and readable errors."""
    status = "completed"
    errors = []
    infos = []
    for msg, payload in events:
        if msg == TASK_CHAIN_ERROR:
            status = "error"
            errors.append(str(payload.get("taskchain", task)))
        elif msg == TASK_CHAIN_STOPPED and status != "error":
            status = "stopped"
        elif msg == SUB_TASK_ERROR:
            errors.append(f"{payload.get('subtask', '')}:{payload.get('first', '')}".strip(":"))
        elif msg == SUB_TASK_EXTRA_INFO and isinstance(payload.get("details"), dict):
            infos.append((payload.get("what"), payload["details"]))
    data = extract(task, infos)
    steps = _steps(events)
    if task == "Custom":
        data["steps"] = steps[-50:]
    if task == "Copilot":
        data["outcome"] = battle_outcome(steps)
    if task in ("Copilot", "Fight"):
        data["potions_used"] = potions_used(steps)
        data["sanity_prompt"] = sanity_prompted(steps)
    return {"status": status, "task": task, "data": data, "errors": errors[-20:]}


def _last(infos, what):
    found = [d for w, d in infos if w == what and d.get("done", True)]
    return found[-1] if found else None


def extract(task: str, infos: list[tuple[str, dict]]):
    if task == "OperBox":
        box = _last(infos, "OperBoxInfo")
        return [op for op in (box or {}).get("own_opers", []) if op.get("own", True)]
    if task == "Depot":
        depot = _last(infos, "DepotInfo")
        data = (depot or {}).get("data", {})
        return json.loads(data) if isinstance(data, str) else data
    if task == "OperProgress":
        return {
            "details": [d for w, d in infos if w == "OperProgressDetail"],
            "summary": _last(infos, "OperProgressSummary"),
        }
    if task == "Fight":
        drops = [d for w, d in infos if w == "StageDrops"]
        return {"drops": drops, "times": len(drops)}
    return {"info": [{"what": w, **d} for w, d in infos[-20:]]}


_session = _Session()
_lock = threading.Lock()
atexit.register(_session.close)


def _no_originite(task: str, params: dict) -> dict:
    """House rule: Originite Prime is never spent on sanity. Potions only when asked for."""
    if params.get("stone", 0):
        raise MaaError("禁止使用源石恢复理智")
    if task == "Fight":
        params = {**params, "stone": 0, "medicine": params.get("medicine", 0)}
    return params


def run_task(task: str, params: dict, timeout: float | None = None) -> dict:
    if task not in TASKS:
        raise ValueError(f"Unsupported MaaCore task: {task}")
    params = _no_originite(task, params)
    with _lock:
        result = _session.run(task, params, timeout or TIMEOUTS.get(task, 600))
    if task in ("OperBox", "Depot") and result["status"] == "completed" and not result["data"]:
        raise MaaError(f"{task} recognition returned no data; open the game home screen and retry")
    return result


def pending_reward(bgr: bytes, width: int, height: int) -> bool:
    """True when the reward panel shows the yellow "三星获得" tag, i.e. the first three-star
    reward (Originite Prime) has not been collected yet. Works for normal, 磨难 and 险地 stages,
    whose star icons differ. Calibrated on 1280x720: band x 920-1269, y 520-575; the tag gives
    ~1000 yellow pixels, item icons alone stay below ~200.
    """
    sx, sy = width / 1280, height / 720
    yellow = 0
    for y in range(int(520 * sy), int(576 * sy)):
        row = y * width
        for x in range(int(920 * sx), min(width, int(1270 * sx))):
            i = (row + x) * 3
            b, g, r = bgr[i], bgr[i + 1], bgr[i + 2]
            if r > 200 and g > 160 and b < 90:
                yellow += 1
    return yellow >= 500 * sx * sy


def count_stars(bgr: bytes, width: int, height: int) -> int:
    """Lit stars in the stage detail header (top right): each is a ~50px wide cyan blob.

    Calibrated on 1280x720 coordinates: band x 860-1279, y 90-145. Unlit stars, the
    auto-deploy lock banner and text produce only small blobs.
    """
    sx, sy = width / 1280, height / 720
    ys = range(int(90 * sy), int(146 * sy))
    columns = []
    for x in range(int(860 * sx), min(width, int(1280 * sx))):
        count = 0
        for y in ys:
            i = (y * width + x) * 3
            b, g, r = bgr[i], bgr[i + 1], bgr[i + 2]
            if b > 180 and g > 140 and r < 120:
                count += 1
        columns.append(count)
    stars, run_width, run_total = 0, 0, 0
    for count in columns + [0]:
        if count >= 4 * sy:
            run_width += 1
            run_total += count
            continue
        if run_width >= 35 * sx and run_total >= 800 * sx * sy:
            stars += 1
        run_width = run_total = 0
    return stars


def play_story(code: str, timeout: float = 300) -> dict:
    """Open a story-only stage (ST) and skip its story with MAA's plot pipeline.

    Fight navigation clicks the node and stops once the detail panel shows the right stage;
    then BattleStartPlot -> SkipBattlePlot -> SkipBattlePlotConfirm -> EndOfPlot runs.
    """
    with _lock:
        params = {"stage": code, "times": 1, "medicine": 0, "stone": 0}
        opened = _session.run("Fight", params, 240, stop_on=STORY_STEPS)
        if opened["status"] != "reached":
            _session.back_to_home()
            opened = _session.run("Fight", params, 240, stop_on=STORY_STEPS)
        if opened["status"] != "reached":
            return {"status": "navigation_failed", "stage": code, "errors": opened["errors"]}
        time.sleep(1.5)
        played = _session.run("Custom", {"task_names": ["BattleStartPlot"]}, timeout)
    steps = played["data"].get("steps", [])
    done = any(s.endswith(("SkipBattlePlotConfirm", "EndOfPlot")) for s in steps)
    return {"status": "completed" if done else "failed", "stage": code, "steps": steps[-8:],
            "errors": played["errors"]}


def open_stage(code: str, timeout: float = 240) -> dict:
    """Navigate to a stage's detail page with Fight's navigation and stop before it starts.

    Copilot's list mode only searches the chapter map that is already on screen, so the
    stage must be opened first. Fight is stopped as soon as the detail page appears, which
    also works for stages without three stars (where auto-deploy is unavailable). The
    header is then read to report how many stars the stage already has.
    """
    with _lock:
        params = {"stage": code, "times": 1, "medicine": 0, "stone": 0}
        result = _session.run("Fight", params, timeout, stop_on=STAGE_DETAIL_STEPS)
        if result["status"] != "reached":
            # A previous battle may have left a result screen or dialog open: go home, retry once.
            _session.back_to_home()
            result = _session.run("Fight", params, timeout, stop_on=STAGE_DETAIL_STEPS)
        if result["status"] != "reached":
            return {"status": "navigation_failed", "stage": code, "errors": result["errors"]}
        if result.get("reached") in ("StartButton1", "BattleStartPre"):
            # Fight clicked 开始行动 before it could be stopped (no auto-deploy box to stop at):
            # the squad screen is open. The in-game back arrow returns to the stage detail.
            time.sleep(2)
            _session.device_size()
            _session.tap(47, 37)
        time.sleep(2)  # let the detail panel finish its animation
        stars = None
        reward = False
        # The panel slides in and the first frames can be stale: read several frames. The
        # first-clear tag decides whether the stage still grants Originite Prime.
        for _ in range(5):
            try:
                frame = _session.capture()
            except MaaError:
                time.sleep(1)
                continue
            reward = reward or pending_reward(*frame)
            stars = max(stars or 0, count_stars(*frame))
            if reward or stars == 3:
                break
            time.sleep(1)
    return {"status": "opened", "stage": code, "stars": stars, "pending_reward": reward,
            "errors": result["errors"]}
