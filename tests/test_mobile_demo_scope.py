"""Demo only hides words on the phone. It must not change what works, sounds or moves."""
from pathlib import Path
import re

DASHBOARD = Path(__file__).parents[1] / 'dashboard'
# Every way to ask whether Demo is on.
READS = re.compile(r'''OrreryDemo\b|dataset\??\.demo(?:Sync)?\b|data-demo(?:-sync)?=|\bdemo\(\)|'''
                   r'''\bdemo(?:\??\.on\b|\[['"]on['"]\])|\bdemo_on\b|state\[['"]on['"]\]''')
# How often each file may ask, and why it has to.
ALLOWED = {
    'mobile/demo_sync.js': (9, 'loads the mask and hides the page until it works'),
    'mobile/mobile.css': (15, 'hides the page until the mask works, initials, and the DEMO badge'),
    'mobile/mobile.js': (1, 'no speech to a page that is hidden'),
    'mobile/stickers.js': (6, 'dots until the mask works, then the same deck'),
    'mobile/conversation.js': (2, 'masks the text of a step'),
    'mobile/conversation_markdown.js': (2, 'masks file locations'),
    'mobile/session_controls.js': (1, 'masks the text of the sheet'),
    'mobile/reader_reply_motion.js': (6, 'masks the words before the same motion'),
    'mobile/reader_voice.js': (2, 'the usual voice for an agent whose name is hidden'),
    'mobile/push.js': (2, 'says that the text of a notification is left out'),
    'mobile_push.py': (4, 'masks the name and leaves the text out of notifications, which show outside the page'),
    'mobile_relay.py': (3, 'dots for a page that cannot mask yet'),
}


def test_demo_only_hides_words():
    files = [*(DASHBOARD / 'mobile').glob('*.*'), *DASHBOARD.glob('mobile*.py')]
    found = {}
    for path in files:
        if path.suffix in {'.js', '.css', '.html', '.py'} and (n := len(READS.findall(path.read_text(encoding='utf-8')))):
            found[path.relative_to(DASHBOARD).as_posix()] = n
    assert found == {name: count for name, (count, _) in ALLOWED.items()}, (
        'Demo only hides words. If this place needs Demo to keep a word hidden, '
        'write the reason in ALLOWED. If it changes a feature, a sound or a motion, remove it.')
