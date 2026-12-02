"""Pinned CN training tables, cached outside the source tree."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

REVISION = "9a71210244df6a1db918b9637a43418c4727a5fd"
SOURCE = f"https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/{REVISION}/zh_CN/gamedata/excel"
TABLES = {"character_table", "gamedata_const", "building_data", "item_table", "skill_table",
          "uniequip_table", "zone_table", "stage_table"}
# Game professions spelled the way MaaCore's battle::parse_role_type accepts them.
ROLE = dict(PIONEER="Pioneer", WARRIOR="Warrior", TANK="Tank", SNIPER="Sniper", CASTER="Caster",
            MEDIC="Medic", SUPPORT="Support", SPECIAL="Special")


def state_dir() -> Path:
    return Path(os.environ.get("MAA_MANAGER_DIR", "~/.maa-box-manager")).expanduser()


def load_config() -> None:
    """Read KEY=VALUE lines from <state dir>/config.env; real environment variables win.

    MCP servers started by desktop apps do not inherit shell exports, so settings such as
    MAA_ADB_ADDRESS or DEEPSEEK_API_KEY live in this file.
    """
    path = state_dir() / "config.env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if key.strip() and value:
            os.environ.setdefault(key.strip(), value)


def resource_dir() -> Path:
    path = Path(os.environ.get("MAA_RESOURCE_DIR", "/Applications/MAA.app/Contents/Resources/resource")).expanduser()
    if (path / "resource").is_dir():
        path = path / "resource"
    if not (path / "battle_data.json").is_file():
        raise ValueError("Set MAA_RESOURCE_DIR to the installed MaaCore resource directory")
    return path


def table(name: str) -> dict:
    if name not in TABLES:
        raise ValueError("Unknown game data table")
    if name in _loaded:
        return _loaded[name]
    _loaded[name] = _read(name)
    return _loaded[name]


_loaded: dict[str, dict] = {}


def _read(name: str) -> dict:
    folder = os.environ.get("MAA_GAMEDATA_DIR")
    file = (Path(folder).expanduser() if folder else state_dir() / REVISION) / f"{name}.json"
    if file.is_file() or folder:
        return json.loads(file.read_bytes())
    with urlopen(f"{SOURCE}/{file.name}", timeout=45) as response:
        body = response.read(40 * 1024 * 1024 + 1)
    if len(body) > 40 * 1024 * 1024:
        raise ValueError(f"Oversized game data table: {name}")
    data = json.loads(body)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Invalid game data table: {name}")
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, delete=False) as tmp:
        tmp.write(body)
    Path(tmp.name).replace(file)
    return data
