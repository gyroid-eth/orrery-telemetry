"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ fe38205 ')
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    assert hashlib.sha256(bundled()).hexdigest() == 'cb159d32ffe02592648d57bc6af140e69aa64f1a82f469964181a03647344f27'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert bundled() == Path(source).read_bytes()


def test_bundled_document_helper_matches_the_reviewed_source():
    header, source = (ROOT / 'dashboard/mobile/conversation_document.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_document.js @ blob 2d28a7a35a2fc410524f19b04641657dc298a14c ')
    assert hashlib.sha256(source).hexdigest() == '87a92af6c9c25d006cf8d942c34f33f0c68236766c6c516432449c28016918de'
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name('conversation_document.js')
        if helper.is_file():
            assert source == helper.read_bytes()
