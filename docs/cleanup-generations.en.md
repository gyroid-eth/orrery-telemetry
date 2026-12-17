# Remove old generations

[日本語](cleanup-generations.md)

On WSL or macOS, stop agents and services first. Run from the checkout while launches, updates and uninstall are suspended. Process checks are snapshots and cannot prevent new launches. Use only for single-user installs without mounts inside generations.

```sh
python3 scripts/cleanup-generations.py --dry-run
# Review every "would remove" line before applying.
python3 scripts/cleanup-generations.py --apply
```

The default is ~/.agentstack. For another installation pass its physical path with `--install-dir` both times. Installation never triggers cleanup. Use `scripts/storage-report.py` for size estimates only.

Cleanup retains the current and previous generation. For older installs missing a previous pointer, supply the directory name verified from update records with `--previous-hermes`, `--previous-dsh` or `--previous-mail` both times. If unsure, omit the option to skip that component.

Cleanup leaves unproven generations (including older DSH receipts without managed_root), shared profiles, custom Mail deployments and renders in place. Historical renders may point to removed venvs. Process inspection requires ps and lsof. A failed inspection stops cleanup. Deletions are permanent.
