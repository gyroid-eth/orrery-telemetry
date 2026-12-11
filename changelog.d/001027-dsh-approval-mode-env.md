### dsh children can use a per-machine approval mode

`AGENTSTACK_DSH_APPROVAL_MODE` sets a per-machine default approval mode for dsh children and survives reinstalls; unset or invalid keeps `workspace-write`, and an explicit spawn choice still wins.
