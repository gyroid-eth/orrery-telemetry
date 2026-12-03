### Fix guarded slash submission on older tmux and Antigravity resume cleanup

On tmux versions without pane output generation, ORRERY can confirm a stable, fully visible single slash choice such as Antigravity's `/mcp` or `/exit`. Antigravity clears its MCP preparation flag when the resume check finishes, including after an error or timeout.
