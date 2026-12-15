### Chrome DevTools でスクリーンショットを保存できる場所を子に案内

Chrome DevTools を使う子の起動時に、保存先に使える一時フォルダーを `node -p "require('os').tmpdir()"` で調べる方法を案内します。macOS の `/tmp` や子の作業フォルダーには保存できない場合があります。`take_screenshot` で `filePath` を省くと、画像が直接返るか、大きな画像の場合は一時ファイルのパスが返ります。
