"""Keep fixture Git commands in their temporary repositories."""

import os
import subprocess


def isolate_git_environment(monkeypatch, home):
    config_home = home / ".config"
    config_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TEMPLATE_DIR", "")
    local_vars = subprocess.check_output(["git", "rev-parse", "--local-env-vars"], text=True)
    for name in local_vars.splitlines():
        monkeypatch.delenv(name, raising=False)
