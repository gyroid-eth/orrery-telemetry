### docs だけの PR で macOS の試験を回さない

`*.md` と `docs/` の画像だけを変える pull request を docs の scope にし、macOS の 4 shard と Windows・Ubuntu の job を回さないようにします。docs の job では README・docs を実際に読む試験（`tests/test_install_examples.py`、`tests/test_delegate_harness.py`）も回します。installer や runtime が入力として読む指示の雛形と skill 定義は、従来どおり全部の試験の対象です。docs の scope には shadow を掛けません。
