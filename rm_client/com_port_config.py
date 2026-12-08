"""解析仓库根目录 com_port_config.h 中的 COM 口 #define 宏定义。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

HEADER_PATH = Path(__file__).resolve().parents[1] / "com_port_config.h"

_DEFINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.*?)\s*$")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")


@dataclass(frozen=True)
class ComPortConfig:
    override_enabled: bool = True
    legacy_video_port: str = "COM15"
    legacy_video_baudrate: int = 961200
    legacy_video_channel: int = 1
    angle_rx_port: str = "COM13"
    angle_tx_port: str = "Stub"
    angle_baudrate: int = 115200
    referee_serial_port: str = "Stub"
    robot_link_port: str = "Stub"
    dt7_port: str = "Auto"
    cc_port: str = "Auto"


def _parse_macros(text: str) -> dict[str, str]:
    cleaned = _LINE_COMMENT_RE.sub("", _BLOCK_COMMENT_RE.sub("", text))
    macros: dict[str, str] = {}
    for line in cleaned.splitlines():
        match = _DEFINE_RE.match(line)
        if not match:
            continue
        name, raw = match.group(1), match.group(2).strip()
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            macros[name] = raw[1:-1].strip()
        else:
            macros[name] = raw
    return macros


def _int_macro(macros: dict[str, str], name: str, default: int, *, min_value: int, max_value: int) -> int:
    raw = macros.get(name)
    if raw is None:
        return default
    token = raw.rstrip("uUlL").strip()
    try:
        value = int(token, 0)
    except ValueError:
        return default
    return value if min_value <= value <= max_value else default


def _str_macro(macros: dict[str, str], name: str, default: str) -> str:
    raw = macros.get(name)
    if raw is None:
        return default
    value = raw.strip()
    return value if value else default


def load_com_port_config(path: Path | None = None) -> ComPortConfig:
    """从 com_port_config.h 读取串口宏定义；文件缺失时回退安全默认值。"""
    target = HEADER_PATH if path is None else Path(path)
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError:
        return ComPortConfig()
    macros = _parse_macros(text)
    return ComPortConfig(
        override_enabled=bool(_int_macro(macros, "POLAR_COM_HEADER_OVERRIDE", 1, min_value=0, max_value=1)),
        legacy_video_port=_str_macro(macros, "POLAR_LEGACY_VIDEO_COM_PORT", "COM15"),
        legacy_video_baudrate=_int_macro(macros, "POLAR_LEGACY_VIDEO_BAUDRATE", 961200, min_value=1200, max_value=3_000_000),
        legacy_video_channel=_int_macro(macros, "POLAR_LEGACY_VIDEO_CHANNEL", 1, min_value=1, max_value=6),
        angle_rx_port=_str_macro(macros, "POLAR_ANGLE_RX_COM_PORT", "COM13"),
        angle_tx_port=_str_macro(macros, "POLAR_ANGLE_TX_COM_PORT", "Stub"),
        angle_baudrate=_int_macro(macros, "POLAR_ANGLE_BAUDRATE", 115200, min_value=1200, max_value=3_000_000),
        referee_serial_port=_str_macro(macros, "POLAR_REFEREE_SERIAL_COM_PORT", "Stub"),
        robot_link_port=_str_macro(macros, "POLAR_ROBOT_LINK_COM_PORT", "Stub"),
        dt7_port=_str_macro(macros, "POLAR_DT7_COM_PORT", "Auto"),
        cc_port=_str_macro(macros, "POLAR_CC_COM_PORT", "Auto"),
    )


def _set_mode_setting(registry: Any, module_name: str, setting_name: str, value: str, *, forbid_auto: bool = False) -> None:
    module = registry.get(module_name) if registry is not None else None
    setting = module.get_setting(setting_name) if module is not None else None
    if setting is None:
        return
    clean = str(value).strip()
    if not clean or (forbid_auto and clean.lower() == "auto"):
        return
    if clean not in setting.options:
        setting.options = [*setting.options, clean]
    setting.value = clean


def apply_com_port_overrides_to_config_data(data: dict[str, Any], config: ComPortConfig | None = None) -> dict[str, Any]:
    """将 com_port_config.h 宏定义叠加到启动加载的配置字典，不原地修改入参。"""
    cfg = load_com_port_config() if config is None else config
    if not cfg.override_enabled or not isinstance(data, dict):
        return data
    modules = data.get("modules")
    if not isinstance(modules, dict):
        return data
    updated_modules = dict(modules)

    def set_setting(module_name: str, setting_name: str, value: Any, *, forbid_auto: bool = False) -> None:
        if module_name not in updated_modules or not isinstance(updated_modules[module_name], dict):
            return
        if isinstance(value, str):
            clean = value.strip()
            if not clean or (forbid_auto and clean.lower() == "auto"):
                return
            value = clean
        mod = dict(updated_modules[module_name])
        settings = dict(mod.get("settings") or {})
        settings[setting_name] = value
        mod["settings"] = settings
        updated_modules[module_name] = mod

    set_setting("CameraFeed", "Legacy Channel", int(cfg.legacy_video_channel))
    set_setting("ControllerAngles", "Angle RX Port", cfg.angle_rx_port, forbid_auto=True)
    set_setting("ControllerAngles", "Angle TX Port", cfg.angle_tx_port, forbid_auto=True)
    set_setting("SerialBridge", "Port", cfg.referee_serial_port)
    set_setting("RobotLink", "Port", cfg.robot_link_port)
    set_setting("RobotLink", "DT7 Port", cfg.dt7_port)
    set_setting("RobotLink", "CC Port", cfg.cc_port)
    return {**data, "modules": updated_modules}


def apply_com_port_overrides_to_registry(registry: Any, config: ComPortConfig | None = None) -> ComPortConfig:
    """当 POLAR_COM_HEADER_OVERRIDE == 1 时，将头文件中的 COM 口宏应用到模块注册表。"""
    cfg = load_com_port_config() if config is None else config
    if not cfg.override_enabled or registry is None:
        return cfg
    camera = registry.get("CameraFeed")
    channel_setting = camera.get_setting("Legacy Channel") if camera is not None else None
    if channel_setting is not None:
        channel_setting.value = int(cfg.legacy_video_channel)
    _set_mode_setting(registry, "ControllerAngles", "Angle RX Port", cfg.angle_rx_port, forbid_auto=True)
    _set_mode_setting(registry, "ControllerAngles", "Angle TX Port", cfg.angle_tx_port, forbid_auto=True)
    _set_mode_setting(registry, "SerialBridge", "Port", cfg.referee_serial_port)
    _set_mode_setting(registry, "RobotLink", "Port", cfg.robot_link_port)
    _set_mode_setting(registry, "RobotLink", "DT7 Port", cfg.dt7_port)
    _set_mode_setting(registry, "RobotLink", "CC Port", cfg.cc_port)
    return cfg
