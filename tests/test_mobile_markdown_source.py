"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ 136b32d ')
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    assert hashlib.sha256(bundled()).hexdigest() == '0ce78cb9cd50bdee14cbcaf58b5b5f29b59dc75bb537828160adc58deee8643d'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert bundled() == Path(source).read_bytes()


@pytest.mark.parametrize('name,blob,digest',[
    ('conversation_document.js','ef45204268b738d38ef30e1fc82ff750927cf0e6',
     'fb234e1fb5b3ef748301a287cf1bbfd310ce44b441c04e0e6434af01956880d1'),
    ('conversation_document_quote.js','769e7fe93e3f199f20ff6a56c990e3457f9d8fe7',
     '0ad090150375cab6f33e1af2395e596ccf0a45e4382e3ca8e2415ee0f0b53e83'),
])
def test_bundled_document_helper_matches_the_reviewed_source(name,blob,digest):
    header, source = (ROOT / 'dashboard/mobile' / name).read_bytes().split(b'\n', 1)
    assert header.startswith(f'// Source: gyroid-eth/orrery bridge/{name} @ blob {blob} '.encode())
    assert hashlib.sha256(source).hexdigest() == digest
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name(name)
        if helper.is_file():
            assert source == helper.read_bytes()
