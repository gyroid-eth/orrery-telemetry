### `WSL_DISTRO_NAME` の無い環境から install しても WSL anchor が黙って止まらないようにしました

WSL 上で `WSL_DISTRO_NAME` の無い環境（`env -i` 等）から `install.sh` を実行したとき、`wslpath -m /` から distro 名を補って systemd unit に書き込み、補えない場合は警告を出して続行します。dashboard 側でも `_wsl_distro()` が `wslpath -m /` で補完し、それでも確定できないときはログに理由を出します。`doctor.sh` の古い・未作成 status の警告でも `WSL_DISTRO_NAME` 欠落を原因として案内します。
