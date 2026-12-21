"""Foreground, explicitly enabled MCP adapter for an existing bundled Mail."""
import sys
from pathlib import Path

from . import server
from .bundled_messages import BundledMessages
from .message_gateway import MessageGateway, run
from .message_requests import message_tools
from .model import LEGACY_MAIL_INSTANCE, ToolError, snapshot


class BundledGateway(MessageGateway):
    label = 'Bundled'
    definitions = message_tools('bundled', LEGACY_MAIL_INSTANCE.pattern)

    def __init__(self, config, profile_path, dashboard=None):
        if config.mode != 'legacy':
            raise server.ConfigurationError('bundled Mail requires legacy adapter mode')
        super().__init__(config, dashboard)
        try:
            self.messages = BundledMessages(profile_path, config.state_dir, config.project_key)
            try:
                self._check_dashboard()
            except BaseException:
                self.close()
                raise
        except Exception:
            raise server.ConfigurationError('fixed bundled sender or Dashboard could not be verified') from None

    def close(self):
        self.messages.runtime.close()

    def _check_dashboard(self):
        try:
            view = snapshot(self.dashboard, 'legacy', project_key=self.config.project_key)
            if self.config.project_key is None and view.instance != self.messages.instance:
                raise ValueError('Mail instance changed')
        except Exception:
            raise ToolError('message_dashboard_mismatch', 'Dashboard and fixed sender scope could not be verified') from None


def enabled_config(env):
    flag = env.get('ORRERY_MCP_ENABLE_MESSAGE', '0').lower()
    if flag in ('0', 'false'):
        return None
    if flag not in ('1', 'true') or env.get('ORRERY_MCP_MODE') != 'legacy':
        raise server.ConfigurationError('bundled messages require explicit opt-in and legacy adapter mode')
    profile = Path(env.get('ORRERY_MCP_DAEMON_PROFILE', ''))
    if not profile.is_absolute() or profile.resolve() != profile or not env.get('ORRERY_MCP_STATE_DIR'):
        raise server.ConfigurationError('set a private absolute sender profile and dedicated state directory')
    return server.Config.from_env({**env, 'ORRERY_MCP_ENABLE_MESSAGE': '0'}), profile


def main(argv=None):
    return run(argv, enabled_config, BundledGateway, 'bundled')


if __name__ == '__main__':
    sys.exit(main())
