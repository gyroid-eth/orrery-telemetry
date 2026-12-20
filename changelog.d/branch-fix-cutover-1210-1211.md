### Homebrew の tmux 更新後も切り替えの事前確認が止まらないように修正

インストーラーは tmux を更新で消える Cellar の版付きパスではなく、PATH で見つけた安定したパス（例: `/opt/homebrew/bin/tmux`）を記録し、確認時にリンク先を同じ所有権・権限検査で検証します。既存のインストール記録が古い版付きパスを指して消えている場合も、安全な検索場所から再解決して検証し、見つからない場合は欠落（更新の可能性）として報告します。誰でも書き込めるディレクトリ直下の symlink や、所有者が root でも自分でもない symlink は道具として受け入れません。

### dashboard の launchd ジョブと nohup 記録を一つのサービスとして扱い、再起動を失敗扱いしないように修正

切り替えの事前確認と再起動では、インストーラーの nohup 記録と `<prefix>.agentdashboard` の launchd ジョブを同じ dashboard として扱います。停止中の nohup 記録がある場合は起動中の launchd ジョブを優先し、systemd と nohup の両方が生きている場合も停止時に両方を止めて確認します。既に読み込まれている launchd ジョブは一度外して読み込み完了を待ってから plist で `bootstrap` し直し、`kickstart` の成否を確認します。常駐ジョブは現在の pid で、一度きりの autostart ジョブは `runs` と `last exit code = 0` で起動を確認します。
