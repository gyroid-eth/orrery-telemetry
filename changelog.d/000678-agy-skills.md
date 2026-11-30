### Antigravity にも同梱 skill を入れる

installer は同梱の `delegate` と `log` を `~/.gemini/config/skills` にも symlink し、manifest に記録します。既存の同名 skill はそのまま残し、uninstall は installer が作った link だけを外します。置き場所は `AGENTSTACK_GEMINI_SKILLS_DIR` で変更できます。
