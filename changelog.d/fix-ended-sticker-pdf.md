### Fixed
- 付箋を出した agent が終わった後でも、付箋が開いている間は PDF と動画を開けるようにしました（`_sticker_file` の `except LookupError` 経路に `?mobile=1` と `sticker_key=key` を渡し、付箋を閉じた直後に続きの `Range` 読込を含めて失効。古い cockpit が `name` なし `mobile=1` を `invalid_query` で断る場合は従来の経路へ戻します）。
