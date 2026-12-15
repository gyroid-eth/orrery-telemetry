### `WSL_DISTRO_NAME` の無い環境から install しても WSL anchor が黙って止まらないようにしました

WSL 上で `WSL_DISTRO_NAME` の無い環境（`env -i` 等）から `install.sh` を実行すると、dashboard の unit にその変数が入らず、WSL anchor が何も言わずに起動しませんでした。dashboard が `wslpath -m /` から distro 名を実行時に補うようにし、それでも確定できないときは dashboard の log に理由を 1 行出します。`doctor.sh` の古い・未作成 status の警告でも、原因の候補として `WSL_DISTRO_NAME` の欠落を案内します。
