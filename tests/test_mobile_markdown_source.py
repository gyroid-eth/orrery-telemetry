"""Bundled parser drift is explicit, even without an upstream checkout."""
import hashlib
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def bundled():
    header, source = (ROOT / 'dashboard/mobile/conversation_markdown.js').read_bytes().split(b'\n', 1)
    assert header.startswith(b'// Source: gyroid-eth/orrery bridge/conversation_markdown.js @ aa255bf6 ')
    return source


def test_bundled_parser_has_the_reviewed_upstream_digest():
    assert hashlib.sha256(bundled()).hexdigest() == 'c02653d21f92b30dc67839091c1f15f85de2883738e0558222b17767b51056cc'


def test_bundled_parser_matches_upstream_byte_for_byte():
    source = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if not source or not Path(source).is_file():
        pytest.skip('ORRERY_MARKDOWN_SOURCE is not available')
    assert bundled() == Path(source).read_bytes()


@pytest.mark.parametrize('name,blob,digest',[
    ('conversation_document.js','ef45204268b738d38ef30e1fc82ff750927cf0e6',
     '41f9708f94eb3c176bd65b1e0e15bcce6438d6916247e0715c317acb0017f08f'),
    ('conversation_document_quote.js','432368c474cbef33ad40c8ad644356830ff7f1fa',
     'f59db9a07c14f6344e1c11998f215523dd0eb462f914d7d803f4c46b21a1541f'),
    ('conversation_find.js','f8910687a2570c2c8b9559b029011cf661fd427c',
     'd7c1587ac706ede27f2530c411af708068b38aadbed0c6279a183ab4803fdeda'),
    ('conversation_find.css','8bd234fe1d32ec50a714cdc7389ef83b52177409',
     '751841d77771946696c0f8042176b0c6c3b2170b9fdf02d391ae00f2a801d63f'),
])
def test_bundled_document_helper_matches_the_reviewed_source(name,blob,digest):
    header, source = (ROOT / 'dashboard/mobile' / name).read_bytes().split(b'\n', 1)
    assert header[3:].startswith(f'Source: gyroid-eth/orrery bridge/{name} @ blob {blob} '.encode())
    assert hashlib.sha256(source).hexdigest() == digest
    upstream = os.environ.get('ORRERY_MARKDOWN_SOURCE')
    if upstream:
        helper = Path(upstream).with_name(name)
        if helper.is_file():
            # The two platform-specific variants are pinned independently.
            upstream_digest = {
                'conversation_document.js': 'fc32171cb29fc47b221884fd6a58ce12fbd08d9abe4b6757c1c687bcf17a200c',
                'conversation_find.css': 'dc913a2c953279474869850641a8177b1287190a0508b59559b93d291344e78e',
            }.get(name, digest)
            assert hashlib.sha256(helper.read_bytes()).hexdigest() == upstream_digest
