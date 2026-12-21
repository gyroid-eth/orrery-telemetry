"""Separate opt-in phase-two entrypoint; the original adapter stays read-only."""
from __future__ import annotations

from pathlib import Path
import sys

from . import server
from .fresh_messages import FreshMessages, NOTE, TOOL_DEFINITIONS
from .message_gateway import MessageGateway, run
from .model import ToolError, snapshot


class FreshGateway(MessageGateway):
    label = 'Fresh'
    definitions = TOOL_DEFINITIONS

    def __init__(self, config: server.Config, policy_path: Path, dashboard=None):
        if config.mode != 'fresh' or config.project_key is not None:
            raise server.ConfigurationError('fresh-only message authority required')
        super().__init__(config, dashboard)
        try:
            self.messages = FreshMessages(policy_path, config.state_dir)
            self._check_dashboard()
        except Exception:
            raise server.ConfigurationError('fixed fresh message policy, client or Dashboard could not be verified') from None

    def _check_dashboard(self) -> None:
        try:
            view = snapshot(self.dashboard, 'fresh')
            if view.instance != self.messages.instance or view.capabilities.get('mail') is not True:
                raise ValueError('mismatched Mail authority')
        except Exception:
            raise ToolError('message_dashboard_mismatch', 'Dashboard and prepared sender must name the same fresh Mail instance') from None


def enabled_config(env: dict[str, str]) -> tuple[server.Config, Path] | None:
    flag = env.get('ORRERY_MCP_ENABLE_MESSAGE', '0').lower()
    if flag in ('0', 'false'):
        return None
    if flag not in ('1', 'true'):
        raise server.ConfigurationError('invalid message enable flag')
    if env.get('ORRERY_MCP_MODE') != 'fresh':
        raise server.ConfigurationError('message opt-in requires fresh mode')
    if not env.get('ORRERY_MCP_STATE_DIR'):
        raise server.ConfigurationError('message opt-in requires an explicit dedicated state directory')
    policy = env.get('ORRERY_MCP_FRESH_MESSAGE_POLICY')
    if not policy or not Path(policy).is_absolute():
        raise server.ConfigurationError('an explicit absolute fresh message policy is required')
    config = server.Config.from_env({**env, 'ORRERY_MCP_ENABLE_MESSAGE': '0'})
    return config, Path(policy)


def main(argv: list[str] | None = None) -> int:
    return run(argv, enabled_config, FreshGateway, 'fresh')


if __name__ == '__main__':
    sys.exit(main())
