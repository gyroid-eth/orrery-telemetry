### WSL2 の Claude Code 起動時に ego lite を選べるように

WSL2 の legacy モードで、standalone の Claude Code エージェントと、子のサンドボックスが無効な親付き Claude Code 子の新規起動に Windows の ego lite を選べます。Dashboard の設定でプロファイルを登録し、New agent、Mobile、または `POST /api/spawn` で選択します。起動前にプロファイルを確認し、そのエージェントの PATH に Windows CLI を呼び出すコマンドを追加します。保存先のパス変換と起動条件は [Launcher ガイド](../docs/launchers.md#wsl2-の子で-ego-lite-を使う)を参照してください。
