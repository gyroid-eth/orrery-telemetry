"""Shared names for the screen relay, its launchers and the dashboard."""

import sys

SERVER = "orrery-screen"
VIEW_TOOLS = ("check_permissions", "list_apps", "list_windows", "get_window_state")
CONTROL_TOOLS = (
    "launch_app", "click", "type_text", "press_key", "hotkey", "scroll", "set_value",
    "invoke_menu", "move_window",
)
def tools_for_platform(platform: str | None = None) -> tuple[str, ...]:
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return VIEW_TOOLS + CONTROL_TOOLS
    return tuple(name for name in VIEW_TOOLS + CONTROL_TOOLS if name != "move_window")


TOOLS = tools_for_platform()
MODES = ("off", "view", "control")
OPERATOR_PATH = "/api/computer-use"
CHILD_PATH = OPERATOR_PATH + "/child"
EVENT_PATH = CHILD_PATH + "/events"
