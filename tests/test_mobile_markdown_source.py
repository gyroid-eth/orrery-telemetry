"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ 0ed525a ')
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    assert hashlib.sha256(bundled()).hexdigest() == '24edf84728ce4e4da1a137153db4652055b765463cb6f3ba4da313a4ec45c8b1'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert bundled() == Path(source).read_bytes()


def test_bundled_document_helper_matches_the_reviewed_source():
    header, source = (ROOT / 'dashboard/mobile/conversation_document.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_document.js @ blob 086c9a46e36e5a8e8401ae65a3e1a003cb754e23 ')
    assert hashlib.sha256(source).hexdigest() == 'd168ec86bf0dfa9a5bca95f74cf83ab5da5158cc5b376dcf9435ecc1fe64fff5'
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name('conversation_document.js')
        if helper.is_file():
            assert source == helper.read_bytes()
