"""Foreground, explicitly enabled MCP adapter for an existing bundled Mail."""
import sys
from pathlib import Path

from . import server
from .bundled_messages import BundledMessages
from .message_gateway import MessageGateway, run
from .model import ToolError, snapshot
from .spawn_requests import SpawnDashboard, SpawnRequests


class BundledGateway(MessageGateway):
    label = 'Bundled'

    def __init__(self, config, profile_path, dashboard=None, launches_path=None):
        if config.mode != 'legacy':
            raise server.ConfigurationError('bundled Mail requires legacy adapter mode')
        super().__init__(config, dashboard)
        try:
            if launches_path is not None:
                self.spawn = SpawnRequests(launches_path, config.state_dir, SpawnDashboard(config.dashboard_url))
            if profile_path is not None:
                self.messages = BundledMessages(profile_path, config.state_dir, config.project_key)
            try:
                self._check_dashboard()
            except BaseException:
                self.close()
                raise
        except Exception:
            raise server.ConfigurationError('fixed bundled sender or Dashboard could not be verified') from None

    def close(self):
        if self.messages:
            self.messages.runtime.close()

    def _check_dashboard(self, kind='message'):
        try:
            view = snapshot(self.dashboard, 'legacy', project_key=self.config.project_key)
            if self.messages and self.config.project_key is None and view.instance != self.messages.instance:
                raise ValueError('Mail instance changed')
        except Exception:
            raise ToolError(f'{kind}_dashboard_mismatch', 'Dashboard and fixed sender scope could not be verified') from None


def _private_file(env, switch, name):
    """The file that one switch needs, or None while the switch is off."""
    flag = env.get(switch, '0').lower()
    if flag in ('0', 'false'):
        return None
    if flag not in ('1', 'true') or env.get('ORRERY_MCP_MODE') != 'legacy':
        raise server.ConfigurationError(f'{switch} requires explicit opt-in and legacy adapter mode')
    path = Path(env.get(name, ''))
    if not path.is_absolute() or path.resolve() != path or not env.get('ORRERY_MCP_STATE_DIR'):
        raise server.ConfigurationError(f'set a private absolute {name} and dedicated state directory')
    return path


def enabled_config(env):
    sender = _private_file(env, 'ORRERY_MCP_ENABLE_MESSAGE', 'ORRERY_MCP_DAEMON_PROFILE')
    launches = _private_file(env, 'ORRERY_MCP_ENABLE_SPAWN', 'ORRERY_MCP_SPAWN_PROFILE')
    if sender is None and launches is None:
        return None
    off = {'ORRERY_MCP_ENABLE_MESSAGE': '0', 'ORRERY_MCP_ENABLE_SPAWN': '0'}
    return server.Config.from_env({**env, **off}), sender, launches


def main(argv=None):
    return run(argv, enabled_config, BundledGateway, 'bundled')


if __name__ == '__main__':
    sys.exit(main())
