"""Focused tests for mobile document, PDF, and image batch comments."""
import base64
import io
import json
import struct
import subprocess
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest

from mobile_reader_browser import phone  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
MOBILE = ROOT / 'dashboard' / 'mobile'


def _run_node(script: str) -> str:
    proc = subprocess.run(
        ['node', '-e', script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return proc.stdout.strip()


def _make_png(width=4, height=4, *, apng=False) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', crc)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    raw = b''.join(b'\x00' + b'\x40\x80\xc0' * width for _ in range(height))
    parts = [b'\x89PNG\r\n\x1a\n', chunk(b'IHDR', ihdr)]
    if apng:
        parts.append(chunk(b'acTL', struct.pack('>II', 1, 0)))
        parts.append(chunk(b'fcTL', struct.pack('>IIIIIHHBB', 0, width, height, 0, 0, 1, 10, 0, 0)))
    parts.append(chunk(b'IDAT', zlib.compress(raw)))
    parts.append(chunk(b'IEND', b''))
    return b''.join(parts)


@pytest.mark.parametrize('provider', ['claude', 'codex', 'antigravity', 'dsh', 'hermes'])
def test_quote_formatter_uses_mobile_single_line_markers_for_all_five_providers(provider):
    # mobile.js storeAttachment emits [image: '/abs/path'] / [file: '/abs/path'] for all 5 providers.
    att_marker = "[file: '/w/notes.txt']"
    crop_marker = "[image: '/w/.orrery-input-images/crop-1.png']"
    out = _run_node(f"""
      const assert = require('assert');
      require('./dashboard/mobile/conversation_document_quote.js');
      const q = globalThis.OrreryDocumentQuote;
      const single = q.formatQuote({{agent:'SampleAgent',path:'/w/doc.md',heading:'H',text:'keep quote'}},'reply');
      assert.strictEqual(single.prefix, 'Reference: SampleAgent · document | File: "/w/doc.md" | Heading: "H" | Quote: "keep quote" | Reply: ');
      const img = q.formatImageAreaNote({{x0:12,y0:24,x1:120,y1:240,width:720,height:480,sha256:'{'b'*64}',cropRef:{json.dumps(crop_marker)},cropLabel:'crop-1.png'}});
      assert.strictEqual(img.heading, 'Image area · 12,24–120,240 px');
      assert.strictEqual(img.text, 'Image area: pixels x0,y0,x1,y1=12,24,120,240 of 720x480; oriented top-left; SHA-256 {'b'*64}; crop: crop-1.png.');
      assert(!img.text.includes('scale 10000'));
      assert(!img.text.includes('; n='));
      const notes = q.formatPins({{notes:[
        {{agent:'SampleAgent',path:'/w/doc.md',heading:'S1',text:'first part',comment:'check',attachments:[{{kind:'file',label:'notes.txt',marker:{json.dumps(att_marker)}}}]}},
        {{agent:'SampleAgent',path:'/w/doc.md',heading:img.heading,text:img.text,comment:'check color',kind:'area',cropRef:{json.dumps(crop_marker)}}},
      ],summary:'existing draft'}});
      const wire = [notes.body,...notes.markers].join(' ');
      assert(!wire.includes('\\n'), 'mobile wire must stay single-line');
      assert(wire.startsWith('Overall: "existing draft" | Note 1: File: "/w/doc.md"'));
      assert(wire.includes('Attachments: "notes.txt (notes.txt)"'));
      assert.strictEqual(wire.split({json.dumps(att_marker)}).length - 1, 1, 'file marker emitted exactly once');
      assert.strictEqual(wire.split({json.dumps(crop_marker)}).length - 1, 1, 'crop marker emitted exactly once');
      assert(!wire.includes(' | Reply: '));
      assert.strictEqual(wire.split('existing draft').length - 1, 1, 'existing draft emitted once');
      // Empty reply must not leave dangling " | Reply: " for area OR single empty text pin
      const noReply = q.formatPins({{notes:[
        {{agent:'SampleAgent',path:'/w/doc.md',heading:img.heading,text:img.text,comment:'look',kind:'area'}},
      ]}});
      assert(!noReply.body.includes(' | Reply: '));
      const emptySingle = q.formatPins({{notes:[
        {{agent:'SampleAgent',path:'/w/doc.md',heading:'H',text:'hello world',comment:''}},
      ]}});
      assert(emptySingle.body.startsWith('Note 1: File: "/w/doc.md"'));
      assert(!emptySingle.body.includes(' | Reply: '));
      console.log('ok');
    """)
    assert out == 'ok'


def test_two_notes_with_same_display_name_disambiguate_by_stored_basename():
    out = _run_node("""
      const assert = require('assert');
      require('./dashboard/mobile/conversation_document_quote.js');
      const q = globalThis.OrreryDocumentQuote;
      const m1 = "[image: '/w/.orrery-input-images/1111aaaa.png']";
      const m2 = "[image: '/w/.orrery-input-images/2222bbbb.png']";
      const notes = q.formatPins({notes:[
        {agent:'SampleAgent',path:'/w/doc.md',heading:'S1',text:'first',comment:'a',attachments:[{kind:'image',label:'shot.png',marker:m1}]},
        {agent:'SampleAgent',path:'/w/doc.md',heading:'S2',text:'second',comment:'b',attachments:[{kind:'image',label:'shot.png',marker:m2}]},
      ]});
      const wire = [notes.body,...notes.markers].join(' ');
      assert(!wire.includes('\\n'));
      assert(wire.includes('Note 1: File: "/w/doc.md" | Heading: "S1" | Quote: "first" | Instruction: "a" | Attachments: "shot.png (1111aaaa.png)"'));
      assert(wire.includes('Note 2: File: "/w/doc.md" | Heading: "S2" | Quote: "second" | Instruction: "b" | Attachments: "shot.png (2222bbbb.png)"'));
      assert.strictEqual(wire.split(m1).length - 1, 1);
      assert.strictEqual(wire.split(m2).length - 1, 1);
      assert(wire.endsWith(' ' + m1 + ' ' + m2));
      console.log('ok');
    """)
    assert out == 'ok'


def test_long_pin_body_preserves_all_notes():
    out = _run_node("""
      const assert = require('assert');
      require('./dashboard/mobile/conversation_document_quote.js');
      const q = globalThis.OrreryDocumentQuote;
      const quotes = Array.from({length: 25}, (_, i) => ({
        agent: 'SampleAgent', path: '/w/spec.md', heading: 'Sec ' + i,
        text: 'Long passage word '.repeat(18) + i,
        comment: 'Fix item ' + i,
      }));
      const {body,markers}=q.formatPins({notes:quotes,summary:'Summary'});
      assert(Buffer.byteLength(body)>4096);
      assert(body.startsWith('Overall: "Summary" | Note 1: File: "/w/spec.md"'));
      assert(body.includes('Note 25: File: "/w/spec.md"'));
      assert.deepStrictEqual(markers,[]);
      console.log('ok');
    """)
    assert out == 'ok'


def test_static_assets_architecture_and_demo_mode_invariants():
    comments_js = (MOBILE / 'conversation_doc_comments.js').read_text(encoding='utf-8')
    comments_css = (MOBILE / 'conversation_doc_comments.css').read_text(encoding='utf-8')
    conv_js = (MOBILE / 'conversation.js').read_text(encoding='utf-8')
    relay_py = (ROOT / 'dashboard' / 'mobile_relay.py').read_text(encoding='utf-8')
    pdf_js = (MOBILE / 'pdf_viewer.js').read_text(encoding='utf-8')
    pdf_css = (MOBILE / 'pdf_viewer.css').read_text(encoding='utf-8')
    mobile_js = (MOBILE / 'mobile.js').read_text(encoding='utf-8')

    assert "'/conversation_doc_comments.js'" in relay_py
    assert "'/conversation_doc_comments.css'" in relay_py
    assert "'/view/conversation/image-region'" in relay_py
    # Demo mode must never disable commenting controls
    assert 'data-demo' not in comments_js
    assert 'data-demo' not in comments_css
    # Only Mail-scoped drafts survive closing the app.
    assert 'localStorage' in comments_js and 'orrery.mobile.pins.v1:' in comments_js
    assert 'sessionStorage' in comments_js
    # Unified region layer CSS lives in doc comments stylesheet, not only pdf_viewer.css
    assert '.doc-region-layer' in comments_css
    assert '.pdf-region-layer' not in pdf_css
    assert 'function bindRegionDraw' in comments_js
    assert 'pointercancel' in comments_js
    assert 'lostpointercapture' in comments_js
    # No fake all-zero SHA-256 fallback
    assert "'0'.repeat(64)" not in conv_js
    # Back button counts popover and sheet
    assert '.doc-comment-popover:not([hidden])' in mobile_js
    assert '.doc-comment-sheet-backdrop' in mobile_js
    assert 'removeStoredIds' in mobile_js
    assert 'removeStoredIds' in comments_js
    assert 'clearStoredKey' not in comments_js
    # No sync-failure stuck Listening pill
    assert 'return Boolean(commentDictation);' in mobile_js
    assert 'if(ok!==true)' in comments_js
    # Remote / target incarnation fallback
    assert 'target?.mail_instance_id' in mobile_js
    assert 'target?.mail_agent_id' in mobile_js
    # modelSwitch blocks document-notes
    assert 'Document notes cannot go with a model switch.' in mobile_js
    # No internal ref: token leaked into outgoing File: path
    assert "imgPath=v.document_path||x.path||v.label||x.label||label" in conv_js
    assert "pdfPath=v.document_path||x.path||v.label||x.label||label" in conv_js
    # Peer-relay allows image-region in both mobile_relay and server
    assert "if relay_path in {'/view/conversation/document', '/view/conversation/image-region', '/view/conversation/path', '/view/conversation/find', '/view/find'}:" in relay_py
    server_py = (ROOT / 'dashboard' / 'server.py').read_text(encoding='utf-8')
    assert '"/view/conversation/image-region"' in server_py
    # Editing notes while preview is open must not rerender/unmount preview (preserves scroll & IME)
    assert "const keepPreview=phase==='editing'&&!!sheet.querySelector('.conversation-preview');" in mobile_js
    # Edit button uses editingId
    assert 'draft?.editingId' in comments_js
    # PDF marks host & real scroller & framing pinch guard
    assert 'getPageMarksHost' in conv_js
    assert "view.querySelector('.pdf-viewer-scroll')" in conv_js
    assert 'if (!numPages || framing) return;' in pdf_js
    assert pdf_js.count('entry.renderedWidth !== renderWidth || entry.cssWidth !== renderWidth') == 2
    # No duplicate unused handle CSS
    assert '.doc-comment-handle' not in comments_css
    # Voice end propagates back to comment popover
    assert 'onDictationEnd' in mobile_js
    assert 'onDictationEnd' in (MOBILE / 'reader_voice.js').read_text(encoding='utf-8')


def test_project_preview_preserves_validated_image_metadata_and_apng():
    from dashboard.mobile_history import project_preview

    sha = 'a' * 64
    png_b64 = base64.b64encode(_make_png(10, 8)).decode('ascii')
    out = project_preview({
        'ok': True, 'kind': 'image', 'mime': 'image/png', 'label': 'a.png',
        'width': 10, 'height': 8, 'data': png_b64,
        'image_version': sha, 'orig_width': 1600, 'orig_height': 1280,
        'extra_leak': 'must-drop',
    })
    assert out['image_version'] == sha
    assert out['orig_width'] == 1600 and out['orig_height'] == 1280
    assert 'animated' not in out
    assert 'extra_leak' not in out

    # Invalid image_version and orig_width dropped
    bad = project_preview({
        'ok': True, 'kind': 'image', 'mime': 'image/png', 'label': 'a.png',
        'width': 10, 'height': 8, 'data': png_b64,
        'image_version': 'not-a-sha', 'orig_width': -5, 'orig_height': 999999,
    })
    assert 'image_version' not in bad
    assert 'orig_width' not in bad and 'orig_height' not in bad

    # APNG detected from acTL chunk even if upstream omits animated flag
    apng_b64 = base64.b64encode(_make_png(4, 4, apng=True)).decode('ascii')
    apng = project_preview({
        'ok': True, 'kind': 'image', 'mime': 'image/png', 'label': 'anim.png',
        'width': 4, 'height': 4, 'data': apng_b64,
    })
    assert apng.get('animated') is True


def test_mobile_history_image_region_validates_response_refs_paths_and_errors():
    from dashboard.mobile_history import HistoryClient, HistoryUnavailable

    client = HistoryClient(port=19999)
    sha = 'c' * 64
    crop_b64 = base64.b64encode(_make_png(10, 8)).decode('ascii')

    # Valid crop passes with allow-list only (drops extra keys)
    ok_resp = {
        'ok': True, 'kind': 'image-crop', 'mime': 'image/png',
        'data': crop_b64, 'crop_width': 10, 'crop_height': 8,
        'pixels': [0, 0, 50, 40], 'orig_width': 100, 'orig_height': 80,
        'image_version': sha, 'secret': 'should-drop',
    }
    with patch.object(client, '_get', return_value=(200, ok_resp)) as mock_get:
        result = client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha, 'box': [0, 0, 5000, 5000]})
        assert result['kind'] == 'image-crop'
        assert 'secret' not in result
        assert mock_get.call_args.args[0] == '/telemetry/conversation/image-region?mobile=1'
        assert mock_get.call_args.kwargs['body']['name'] == 'SampleAgent'

    # Verify-only mode returns clean allow-list
    with patch.object(client, '_get', return_value=(200, {'ok': True, 'extra': 1})):
        assert client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha}) == {'ok': True}

    # Mismatched PNG dimensions rejected
    bad_dim = {**ok_resp, 'crop_width': 99}
    with patch.object(client, '_get', return_value=(200, bad_dim)):
        with pytest.raises(HistoryUnavailable) as exc:
            client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha, 'box': [0, 0, 5000, 5000]})
        assert exc.value.code == 'preview_unavailable'

    # Invalid base64 rejected
    bad_b64 = {**ok_resp, 'data': '!!!not-base64!!!'}
    with patch.object(client, '_get', return_value=(200, bad_b64)):
        with pytest.raises(HistoryUnavailable) as exc:
            client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha, 'box': [0, 0, 5000, 5000]})
        assert exc.value.code == 'preview_unavailable'

    # Oversized crop rejected at 4 MiB mobile cap
    big_resp = {**ok_resp, 'data': 'A' * (((4 * 1024 * 1024 + 2) // 3) * 4 + 4)}
    with patch.object(client, '_get', return_value=(200, big_resp)):
        with pytest.raises(HistoryUnavailable) as exc:
            client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha, 'box': [0, 0, 5000, 5000]})
        assert exc.value.code == 'preview_too_large'

    # Sticker ref rejected before upstream call
    sticker_ref = client.sticker_ref('SampleAgent', 'stk-1')
    with patch.object(client, '_get') as mock_get:
        with pytest.raises(HistoryUnavailable) as exc:
            client.image_region('SampleAgent', {'ref': sticker_ref, 'image_version': sha, 'box': [0, 0, 5000, 5000]})
        assert exc.value.code == 'invalid_reference'
        mock_get.assert_not_called()

    # Relative path and control characters rejected
    for bad_path in ('relative.png', '/w/bad\n.png', '/w/bad\x00.png'):
        with pytest.raises(HistoryUnavailable) as exc:
            client.image_region('SampleAgent', {'path': bad_path, 'image_version': sha})
        assert exc.value.code == 'invalid_reference'

    # reference_expired maps to LookupError (HTTP 410 in relay)
    with patch.object(client, '_get', return_value=(400, {'ok': False, 'error': 'reference_expired'})):
        with pytest.raises(LookupError):
            client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha})

    # Animated GIF and history_slow preserve exact codes
    for code in ('image_animated', 'history_slow', 'history_unavailable'):
        with patch.object(client, '_get', return_value=(400, {'ok': False, 'error': code})):
            with pytest.raises(HistoryUnavailable) as exc:
                client.image_region('SampleAgent', {'path': '/w/a.png', 'image_version': sha, 'box': [0, 0, 5000, 5000]})
            assert exc.value.code == code


def test_remove_stored_ids_keeps_unsent_notes_and_edits():
    out = _run_node("""
      const assert = require('assert');
      const mem = new Map();
      globalThis.sessionStorage = {
        getItem: k => mem.has(k) ? mem.get(k) : null,
        setItem: (k, v) => mem.set(k, v),
        removeItem: k => mem.delete(k),
      };
      require('./dashboard/mobile/conversation_doc_comments.js');
      const api = globalThis.OrreryMobileDocComments;
      const key = 'orrery.mobile.doc-notes.v1:Sample:1:spec.md';
      sessionStorage.setItem(key, JSON.stringify([
        {id: 'n1', path: 'spec.md', text: 'first'},
        {id: 'n2', path: 'spec.md', text: 'second'},
      ]));
      api.removeStoredIds(key, ['n1']);
      const left = JSON.parse(sessionStorage.getItem(key));
      assert.strictEqual(left.length, 1);
      assert.strictEqual(left[0].id, 'n2');
      api.removeStoredIds(key, ['n2']);
      assert.strictEqual(sessionStorage.getItem(key), null);
      console.log('ok');
    """)
    assert out == 'ok'


def test_mobile_relay_image_region_and_peer_relay_allowlist():
    from dashboard import mobile_relay

    assert '/view/conversation/image-region' in mobile_relay.PEER_RELAY_ALLOWED_POST_PATHS
    relay_src = (ROOT / 'dashboard' / 'mobile_relay.py').read_text(encoding='utf-8')
    assert "def _image_region_post(self):" in relay_src
    assert relay_src.count("def _image_region_post(self):") == 1
    assert "self._admitted(write=True)" in relay_src
    assert "if not self.server.ensure_known_name(name):" in relay_src
    assert "re.fullmatch(r'[0-9a-f]{64}\\Z', image_version)" in relay_src
    assert "503 if code in {'history_slow', 'history_unavailable'}" in relay_src


def test_human_labels_strip_machine_metadata_without_changing_wire_text():
    out = _run_node("""
      const assert = require('assert');
      require('./dashboard/mobile/conversation_doc_comments.js');
      const api = globalThis.OrreryMobileDocComments;
      assert.strictEqual(api.humanHeading({kind:'area', heading:'PDF area · page 2 · TeX location unverified'}), 'PDF · page 2');
      assert.strictEqual(api.humanHeading({kind:'text', heading:'PDF text · page 1 · TeX location unverified'}), 'PDF text · page 1');
      assert.strictEqual(api.humanQuote({kind:'area', page:3, text:'PDF area: physical page 3; ...'}), 'Selected area on page 3');
      assert.strictEqual(api.humanQuote({kind:'area', heading:'Image area · 10,20–30,40 px', text:'Image area: pixels ...'}), 'Selected area (10,20–30,40 px)');
      console.log('ok');
    """)
    assert out == 'ok'


def test_media_forward_document_path_only_when_allowed():
    import base64
    from dashboard import mobile_history as history

    client = history.HistoryClient(1)
    pdf_raw = {'ok': True, 'kind': 'pdf', 'mime': 'application/pdf', 'media': 'm' * 32,
               'label': 'report.pdf', 'document_path': '/workspace/docs/report.pdf'}
    assert client._project_file('Vega', pdf_raw)['document_path'] == '/workspace/docs/report.pdf'
    assert 'document_path' not in client._project_file('Vega', pdf_raw, documents=False)
    assert 'document_path' not in client._project_file('Vega', pdf_raw, sticker_key='stk-1')
    assert 'document_path' not in client._project_file('Vega', {**pdf_raw, 'document_path': 'ref:' + 'a' * 32})
    assert 'document_path' not in client._project_file('Vega', {k: v for k, v in pdf_raw.items() if k != 'document_path'})
    video_raw = {**pdf_raw, 'kind': 'video', 'mime': 'video/mp4', 'label': 'clip.mp4',
                 'document_path': '/workspace/docs/clip.mp4'}
    assert client._project_file('Vega', video_raw)['document_path'] == video_raw['document_path']
    assert 'document_path' not in client._project_file('Vega', video_raw, documents=False)
    assert 'document_path' not in client._project_file('Vega', video_raw, sticker_key='stk-1')
    for invalid in ('clip.mp4', '/workspace/clip.mp4\n'):
        assert 'document_path' not in client._project_file('Vega', {**video_raw, 'document_path': invalid})
    doc_ref = client._issue_ref('Vega', 'd' * 32, kind='document')
    client._document_request = lambda token, req: pdf_raw
    assert client.document('Vega', doc_ref, {'target': 'report.pdf', 'wiki': True, 'media': 'pdf'})['document_path'] == '/workspace/docs/report.pdf'
    img_raw = {'ok': True, 'kind': 'image', 'mime': 'image/png', 'label': 'boat.png',
               'width': 4, 'height': 4, 'data': base64.b64encode(_make_png(4, 4)).decode('ascii'),
               'document_path': '/workspace/shots/boat.png'}
    assert client._project_file('Vega', img_raw)['document_path'] == '/workspace/shots/boat.png'
    assert 'document_path' not in client._project_file('Vega', img_raw, documents=False)
    assert 'document_path' not in client._project_file('Vega', img_raw, sticker_key='stk-1')


def test_has_unsent_draft_detects_open_popover_text_and_attachments():
    out = _run_node("""
      const assert = require('assert');
      let pop = null;
      globalThis.document = {querySelector: sel => sel === '.doc-comment-popover:not([hidden])' ? pop : null};
      require('./dashboard/mobile/conversation_doc_comments.js');
      const api = globalThis.OrreryMobileDocComments;
      assert.strictEqual(api.hasUnsentDraft(), false);
      const makePop = (text, hasAtt) => ({
        querySelector: sel => sel === '.doc-comment-input' ? {value: text} : (sel === '.doc-comment-att' && hasAtt ? {} : null),
      });
      pop = makePop('', false);
      assert.strictEqual(api.hasUnsentDraft(), false);
      pop = makePop('   ', false);
      assert.strictEqual(api.hasUnsentDraft(), false);
      pop = makePop('書きかけ', false);
      assert.strictEqual(api.hasUnsentDraft(), true);
      pop = makePop('', true);
      assert.strictEqual(api.hasUnsentDraft(), true);
      console.log('ok');
    """)
    assert out == 'ok'


@pytest.mark.parametrize("scenario", ["picker", "slow", "failure", "stop", "other_record"])
def test_comment_input_lifecycle(scenario):
    _run_node("const scenario=" + json.dumps(scenario) + ";"+ r"""
const assert=require('node:assert/strict'),js=require('fs').readFileSync('dashboard/mobile/mobile.js','utf8');
const part=(a,b)=>js.slice(js.indexOf(a),js.indexOf(b,js.indexOf(a)));
let generation=1,name='A',target={revision:2,choice:'A'},capability={epoch:1},previewOK=true,
 attachmentAccess={file:true},attachmentController=null,pendingAttachmentSelection=null,
 attachmentProbeController=null,checkingView=false,phase='editing',attachments=[],attachmentLost=false;
const input={click(){},files:[{name:'a.md',size:1}]},document={createElement:()=>input,hidden:false},
 relayPrefix='',window={},ref=()=>null,sessionIdentity=()=>null,conversation=()=>null,identityVerified=()=>!readingOther,busy=()=>false,MAX_ATTACHMENTS=5,fileLimit=5,sheet={open:true},
 attachmentType=()=>({kind:'file'}),storeAttachment=async()=>':file:',render=()=>{},attachmentReasons={},
 voiceTarget=()=>name,answeringInTerminal=()=>false,voice={active:()=>false,startDictation(){}};
const results=[],imageTypes=[];
let readingOther=false,message='';
const draftText=()=>'',inputText=s=>s,validText=()=>true;
eval(part('let commentDictation=', 'function dictate(')+part('function flushAttachmentSelection','function readAttachment')+
 part('function uploadBatch','function currentSteerTarget')+`
if(scenario==='other_record'){
 const pending=uploadAttachments(input.files,'file');
 readingOther=true;
 pending.then(()=>assert.equal(attachments.length,1,'Keep the photo chosen before switching'));
}else if(scenario==='picker'){
 const progress=[];
 pickCommentAttachment(a=>results.push(a.marker),assert.fail,5,s=>progress.push(s));
 document.hidden=true;previewOK=false;input.onchange();generation++;
 assert.equal(progress[0].jobs[0].label,'a.md');
 document.hidden=false;previewOK=true;flushAttachmentSelection();
 assert.ok(progress[0].jobs[0].controller);
 setImmediate(()=>assert.deepEqual(results,[':file:']));
}else{
 startCommentDictation(()=>true,r=>results.push(r),s=>results.push(s));
 if(scenario==='stop'){
  stopCommentDictation();
  assert.deepEqual(results,['Starting','']);
 }else if(scenario==='failure'){
  stopCommentDictation(true,'Microphone unavailable');
  assert.deepEqual(results,['Starting','Microphone unavailable']);
 }else{
  assert.deepEqual(results,['Starting']);
  commentDictation.onStatus('Ready');
  assert.deepEqual(results,['Starting','Ready']);
 }
}`);
""")


@pytest.mark.parametrize('phone', [(390, 844), (820, 1180)], indirect=True)
def test_sheet_tools_follow_the_editing_note(phone):
    _, js, wait, _ = phone
    js((MOBILE / 'conversation_doc_comments.js').read_text())
    js("""(()=>{
      const link=document.createElement('link');
      link.rel='stylesheet';link.href='/conversation_doc_comments.css';document.head.append(link);
      const host=document.createElement('dialog'),head=document.createElement('header');
      document.body.append(host);host.append(head);host.showModal();
      const key='orrery.mobile.pins.v1:sheet',path='/folder/'+ 'a'.repeat(100)+'.md';
      const notes=['area','text','ink'].map(kind=>({id:kind,storagePath:path,kind,comment:kind,attachments:[]}));
      localStorage.setItem(key,JSON.stringify({notes}));
      window.savedNotes=()=>JSON.parse(localStorage.getItem(key)).notes;
      OrreryMobileDocComments.createSession({agent:'SampleAgent',host,head,path,terminal:{
        pinKey:()=>key,
        startCommentDictation(write,end,status){
          window.lastWord=()=>{write('spoken');status('Finished');end('')};return true;
        },
        finishCommentDictation(){if(!window.delayWord)lastWord();return true},
        pickCommentAttachment(add,error,remaining,progress){
          progress({rows(){},explain:()=>true,dismiss(){}});
          window.addFile=()=>{add({kind:'file',label:'map.txt'});progress(null)};
        }
      }});
      head.querySelector('.doc-comment-badge').click();
      window.edits=host.querySelectorAll('.doc-comment-edit');
      window.buttons=()=>[...host.querySelectorAll('.doc-comment-sheet .doc-comment-ico')].filter(b=>b.offsetWidth);
    })()""")
    wait("!!document.querySelector('link[href=\"/conversation_doc_comments.css\"]').sheet")
    assert js("buttons().length") == 0
    for i in range(3):
        js(f"edits[{i}].focus()")
        assert js(f"buttons().length===2 && buttons().every(b=>edits[{i}].parentNode.contains(b))")
        js("buttons()[0].focus();buttons()[0].click();buttons()[1].click()")
        js(f"edits[{(i+1)%3}].focus();addFile()")
        assert js(f"savedNotes()[{i}].comment") == ['area spoken', 'text spoken', 'ink spoken'][i]
        assert js(f"savedNotes()[{i}].attachments.map(a=>a.label)") == ['map.txt']
    js("buttons()[0].click();buttons()[1].click();document.querySelector('.doc-comment-sheet-head button').click()")
    before = js("savedNotes()")
    js("lastWord();addFile()")
    assert js("savedNotes()") == before

    # Deleting a sibling rebuilds every editor. Protect pending work in the first one.
    js("""document.querySelector('.doc-comment-badge').click();
        window.edits=document.querySelectorAll('.doc-comment-edit');
        window.removeSecond=()=>document.querySelector('[title="Remove note 2"]').click();
        window.delayWord=true;
        edits[0].focus();buttons()[0].click();edits[1].focus();removeSecond()""")
    assert js("savedNotes().length") == 3
    assert js("document.querySelector('.doc-comment-sheet > .doc-comment-status').textContent")
    js("lastWord();edits[0].focus();buttons()[1].click();removeSecond()")
    assert js("savedNotes().length") == 3
    js("addFile();removeSecond()")
    assert js("savedNotes().map(n=>n.id)") == ['area', 'ink']
    assert js("savedNotes()[0].comment") == 'area spoken spoken'
    assert js("savedNotes()[0].attachments.map(a=>a.label)") == ['map.txt', 'map.txt']


@pytest.mark.parametrize('scenario', ['picker', 'late', 'agent', 'restart', 'slow', 'failure', 'stop', 'finish', 'save'])
def test_comment_touch(phone, scenario):
    client, js, wait, state = phone
    state['files'] = True
    recipient = dict(name='SampleAgent', pane_label='Window 0 · pane 0', choice='a'*64,
                     revision='b'*64, mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state['targets'] = [recipient]
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent'," + json.dumps(recipient) + ")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false")
    js((MOBILE / "conversation_doc_comments.js").read_text())
    js("""(()=>{
      const host=document.createElement('dialog');document.body.append(host);host.showModal();
      window.sessionTest=OrreryMobileDocComments.createSession({agent:'SampleAgent',path:'/a.md',host,
        terminal:{...OrreryMobileTerminal,stopCommentDictation(){finish('')},
          finishCommentDictation(){window.finishing=true;return true},startCommentDictation(write,end,status){
          window.last=()=>{write('last');status('Finished');end('')};
          window.finish=end;window.ready=()=>{status('Ready');write('hello')};return true;
        }}});
      sessionTest.openForArea({heading:'Sample',text:'quote',rect:{top:100,bottom:110}});
      window.pop=host.querySelector('.doc-comment-popover');
      pop.querySelector('textarea').value='draft';
      HTMLInputElement.prototype.click=function(){window.picker=this};
    })()""")
    title = 'Attach photo or file' if scenario in ('picker', 'late', 'agent', 'restart') else 'Dictation'
    point = js(f"""(()=>{{const r=pop.querySelector('[title="{title}"]').getBoundingClientRect();
      return {{x:r.x+r.width/2,y:r.y+r.height/2}}}})()""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    if scenario in ('picker', 'late', 'agent', 'restart'):
        wait('!!window.picker')
        js("""(()=>{
          const dt=new DataTransfer();dt.items.add(new File(['text'],'a.md'));picker.files=dt.files;
          Object.defineProperty(document,'hidden',{configurable:true,value:true});
          document.dispatchEvent(new Event('visibilitychange'));
        })()""")
        if scenario != 'late':
            js("picker.dispatchEvent(new Event('change'))")
        state['targets'] = [dict(recipient, choice='c'*64)]
        if scenario == 'late':
            state['targets'][0]['revision'] = 'b'*32+'e'*32
            state['events'].append(dict(id='next', kind='text', role='assistant',
                                        text='Still processing', ts='2026-01-01T08:47:00Z'))
        if scenario == 'agent':
            state['targets'][0]['mail_agent_id'] += 1
        if scenario == 'restart':
            state['targets'][0]['revision'] = 'd'*64
        js("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
        if scenario == 'late':
            wait("document.querySelector('#terminal-sheet').textContent.includes('Still processing')")
            wait("document.querySelector('#terminal-image-add')?.disabled===false")
            js("picker.dispatchEvent(new Event('change'))")
        if scenario in ('agent', 'restart'):
            wait("pop.innerText.includes('Recipient changed')")
            assert js("!pop.querySelector('.doc-comment-att') && pop.querySelector('textarea').value==='draft'")
            return
        wait("pop.querySelector('.doc-comment-att') && pop.querySelector('textarea').value==='draft'")
        if scenario == 'late':
            uploads = [body for op, body in state['calls'] if op == 'file' and body.get('file')]
            assert [(body['choice'], body['revision']) for body in uploads] == [('c'*64, 'b'*32+'e'*32)]
    elif scenario in ('finish', 'save'):
        js("ready()")
        js("pop.querySelector('.doc-comment-act.is-primary').click()" if scenario == 'save'
           else "pop.querySelector('.doc-comment-ico').click()")
        assert js("window.finishing && !pop.hidden && pop.innerText.includes('Transcribing')")
        js("last()")
        assert js("pop.hidden") == (scenario == 'save')
        assert js("pop.querySelector('textarea').value==='draft hello last'")
        assert not js("pop.querySelector('.doc-comment-ico').disabled")
    elif scenario == 'stop':
        wait("pop.innerText.includes('Starting')")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        wait("!pop.innerText.includes('Starting')")
        assert 'Dictation stopped.' not in js('pop.innerText')
    elif scenario == 'failure':
        js("finish('Microphone unavailable')")
        assert 'Microphone unavailable' in js("pop.innerText")
    else:
        assert 'Starting' in js("pop.innerText")
        js("new Promise(resolve=>setTimeout(()=>{ready();resolve()},8000))")
        assert 'Listening' in js("pop.innerText")
        assert js("pop.querySelector('textarea').value") == 'draft hello'


def test_slow_attachment_probe_retries_legacy_denial_and_checks_pane():
    _run_node(r"""
const assert=require('node:assert/strict'),js=require('fs').readFileSync('dashboard/mobile/mobile.js','utf8');
const source=js.slice(js.indexOf('async function probeAttachments'),js.indexOf('function renderAttachments'));
let now=0,target={choice:'A',revision:1},generation=1,capability={epoch:1},
 attachmentProbe='',attachmentProbeController=null,attachmentAccess={image:false,file:false},calls=0;
const sheet={open:true},refreshAttachmentControls=()=>{},Date={now:()=>now};
async function request(kind,at){
 calls++;
 return {target:at,enabled:calls>2};
}
eval(source+`
(async()=>{
 await probeAttachments();
 assert.equal(attachmentAccess.file,false);
 now+=2000;
 const slow=probeAttachments();
 for(let i=0;i<6;i++){
  now+=1000;target={...target,revision:target.revision+1};probeAttachments();
 }
 await slow;
 assert.equal(attachmentAccess.file,true);
 for(let i=0;i<20;i++){now+=5000;target={...target,revision:i};await probeAttachments();}
 assert.equal(calls,4);
 attachmentAccess={image:false,file:false};target={choice:'B',revision:1};
 const stale=probeAttachments();target={choice:'C',revision:1};await stale;
 assert.equal(attachmentAccess.image,false);
})();
`);
""")


def test_crop_retry_preserves_image_and_box():
    _run_node(r"""
const assert=require('node:assert/strict'),js=require('fs').readFileSync('dashboard/mobile/mobile.js','utf8');
eval(js.slice(js.indexOf('async function cropRegion'),js.indexOf('async function sendDocNotes'))+`
(async()=>{
 const note={imageVersion:'a'.repeat(64),box:[1,2,3,4]};
 const target={prefix:'/peer',body:{name:'A',ref:'old'},documentPath:'/img.png'};
 for(const [status,error,count,reason] of [
  [404,'not_found',1,'Update ORRERY'],[410,'reference_expired',2,'expired'],[503,'peer_relay_unavailable',2,'Cannot reach'],
  [503,'history_slow',2,'timed out'],[400,'preview_changed',1,'Image changed'],
  [400,'image_animated',1,'Animated'],[502,'recover',2,null]]){
  const calls=[];
  global.fetch=async(url,opts)=>{
   calls.push(JSON.parse(opts.body));
   if(error==='recover'&&calls.length===2)return {ok:true,status:200,json:async()=>({ok:true,kind:'image-crop',data:'png'})};
   return {status,json:async()=>({error})};
  };
  const result=await cropRegion(target,note,{},()=>true);
  if(reason)assert.ok(result.error.includes(reason));else assert.equal(result.data,'png');
  assert.equal(calls.length,count);
  for(const [i,body] of calls.entries())assert.deepEqual(body,{
   ...(i&&status===410?{name:'A',path:'/img.png'}:target.body),image_version:note.imageVersion,box:note.box});
 }
})()`);
""")


def test_durable_pin_identity_and_storage_failure():
    _run_node("""
    const assert=require('node:assert/strict'),mem=new Map();
    globalThis.localStorage={getItem:k=>mem.get(k),setItem:(k,v)=>mem.set(k,v),removeItem:k=>mem.delete(k)};
    require('./dashboard/mobile/conversation_doc_comments.js');
    const {writeDraft,readDraft,removeStoredIds}=OrreryMobileDocComments;
    const key='orrery.mobile.pins.v1:12345678-1234-1234-1234-123456789abc:42';
    const note={id:'1',comment:'voice',attachments:[{kind:'image',marker:'image-path',url:'blob:temp',file:{}}]};
    assert.ok(writeDraft(key,{notes:[note],summary:'overall'}));
    assert.deepEqual(readDraft(key+'1').notes,[]);
    assert.deepEqual(readDraft(key).notes[0].attachments,[{kind:'image',marker:'image-path'}]);
    removeStoredIds(key,['1']);
    assert.equal(readDraft(key).summary,'overall');
    const draft=readDraft(key);
    draft.notes.push(note);
    localStorage.setItem=()=>{throw Error('quota')};
    assert.equal(writeDraft(key,draft),false);
    assert.equal(readDraft(key).notes[0].comment,'voice');
    """)


def test_pin_wire_and_expired_uploads():
    _run_node("""
    const assert=require('node:assert/strict');
    require('./dashboard/mobile/conversation_document_quote.js');
    require('./dashboard/mobile/conversation_doc_comments.js');
    const {expiredAttachment}=OrreryMobileDocComments;
    const {formatPins}=OrreryDocumentQuote;
    const file={uploaded:Date.now(),marker:"[image: '/image.png']",label:'photo'};
    const draft={summary:'overall',notes:[{path:'a.md',text:'line'}, {path:'b.pdf',text:'page',attachments:[file]}]};
    const {body,markers}=formatPins(draft);
    assert.ok(body.startsWith('Overall: "overall" | Note 1: File: "a.md"'));
    assert.ok(body.includes('Note 2: File: "b.pdf"'));
    assert.deepEqual(markers,[file.marker]);
    assert.ok(!body.includes('Around:'));
    draft.notes[0].around='context';
    assert.ok(formatPins(draft).body.includes('Quote: "line" | Around: "context"'));
    assert.equal(expiredAttachment(draft),'');
    file.uploaded-=7*86400000;
    assert.match(expiredAttachment(draft),/^Note 2:/);
    draft.notes=[];
    assert.equal(formatPins(draft).body,'Overall: "overall"');
    draft.attachments=[file];
    assert.match(expiredAttachment(draft),/^Overall:/);
    """)
