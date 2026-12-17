import base64
import importlib
import io
import json
import os
import sys
import time
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from firestore_listener import FirestoreSyncListener, WebChannelFrameParser
from pusher_live import ChunkAssembler, PresenterLiveMonitor, classify_client_event, parse_slide_identifier
from sync.domains.setlist import SetlistSyncDomain
from worshiptools_api import UPLOAD_CHUNK_SIZE, Worshiptools_API


def _make_jwt(exp_offset_seconds: int) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": int(time.time()) + exp_offset_seconds}).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _make_wt_api(monkeypatch) -> Worshiptools_API:
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-wt-token")
    api = Worshiptools_API("u@example.com", "pw", "acc-123")
    api.firebase_token = _make_jwt(3600)
    api._firebase_config = {"apiKey": "test-api-key", "storageBucket": "we-data"}
    api.storage_bucket = "we-data"
    return api


def _make_jpeg_bytes(size=(16, 9)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(30, 60, 90)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_synthetic_pptx() -> bytes:
    """
    Create a minimal in-memory .pptx with:
      - slide1 (visible) with notesSlide1 containing body note + sldNum placeholder (ignored)
      - slide2 (hidden, show="0") with notesSlide2 (must be skipped)
      - slide3 (visible) with notesSlide3 containing multi-paragraph note
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "ppt/presentation.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                            xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
              <p:sldIdLst>
                <p:sldId id="256" r:id="rId1"/>
                <p:sldId id="257" r:id="rId2"/>
                <p:sldId id="258" r:id="rId3"/>
              </p:sldIdLst>
            </p:presentation>""",
        )
        z.writestr(
            "ppt/_rels/presentation.xml.rels",
            """<?xml version="1.0" encoding="UTF-8"?>
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
              <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
              <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide3.xml"/>
            </Relationships>""",
        )
        z.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        z.writestr(
            "ppt/slides/slide2.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" show="0"/>',
        )
        z.writestr(
            "ppt/slides/slide3.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        for num, target in [(1, "../notesSlides/notesSlide1.xml"), (2, "../notesSlides/notesSlide2.xml"), (3, "../notesSlides/notesSlide3.xml")]:
            z.writestr(
                f"ppt/slides/_rels/slide{num}.xml.rels",
                f"""<?xml version="1.0" encoding="UTF-8"?>
                <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
                  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="{target}"/>
                </Relationships>""",
            )
        z.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                     xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree>
                <p:sp>
                  <p:nvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>IGNORED_IMG</a:t></a:r></a:p></p:txBody>
                </p:sp>
                <p:sp>
                  <p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>First </a:t></a:r><a:r><a:t>note</a:t></a:r></a:p></p:txBody>
                </p:sp>
                <p:sp>
                  <p:nvSpPr><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>1</a:t></a:r></a:p></p:txBody>
                </p:sp>
              </p:spTree></p:cSld>
            </p:notes>""",
        )
        z.writestr(
            "ppt/notesSlides/notesSlide2.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                     xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree>
                <p:sp>
                  <p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>
                  <p:txBody><a:p><a:r><a:t>HIDDEN_SLIDE_NOTE</a:t></a:r></a:p></p:txBody>
                </p:sp>
              </p:spTree></p:cSld>
            </p:notes>""",
        )
        z.writestr(
            "ppt/notesSlides/notesSlide3.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
            <p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                     xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
              <p:cSld><p:spTree>
                <p:sp>
                  <p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>
                  <p:txBody>
                    <a:p><a:r><a:t>Line A</a:t></a:r></a:p>
                    <a:p><a:r><a:t>Line B</a:t></a:r></a:p>
                  </p:txBody>
                </p:sp>
              </p:spTree></p:cSld>
            </p:notes>""",
        )
    return buf.getvalue()


def _make_resp(status=200, json_data=None, headers=None, content=b"{}"):
    r = MagicMock()
    r.status_code = status
    r.headers = headers or {}
    r.content = content if json_data is None else json.dumps(json_data).encode()
    r.json.return_value = json_data if json_data is not None else {}
    if status >= 400:
        r.raise_for_status.side_effect = RuntimeError(f"HTTP {status}")
    else:
        r.raise_for_status.return_value = None
    return r


# ---------------------------------------------------------------------------
# 1. Worshiptools_API tests
# ---------------------------------------------------------------------------

def test_get_write_metadata_uses_user_endpoint(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "user-uuid-42", "firstName": "Hannah"})

    meta = api.get_write_metadata()

    api._request_root.assert_called_once_with("GET", "user")
    assert meta["user"] == {"id": "user-uuid-42", "name": "Hannah"}
    assert meta["client"]["name"] == "Presenter 2026.1.15"
    assert meta["client"]["id"]
    assert api.firebase_uid == "user-uuid-42"

    # Second call uses cache
    api.get_write_metadata()
    assert api._request_root.call_count == 1


def test_create_service_uses_presenter_2026_schema(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Lukas"})

    captured = {}

    def fake_post(url, headers=None, json=None):
        captured["url"] = url
        captured["json"] = json
        return _make_resp(200, {"name": "created"})

    with patch("worshiptools_api.requests.post", side_effect=fake_post):
        api.create_service("st-1", ["2026-12-20T10:00:00Z"], name="4. Advent")

    fields = captured["json"]["fields"]
    data_fields = fields["data"]["mapValue"]["fields"]
    assert data_fields["cuelist_status"]["integerValue"] == "1"
    assert data_fields["cuelist_id"]["stringValue"] == ""
    times = fields["service"]["mapValue"]["fields"]["times"]["arrayValue"]["values"]
    assert times[0]["mapValue"]["fields"]["type"]["stringValue"] == ""
    user_fields = fields["user"]["mapValue"]["fields"]
    assert user_fields["id"]["stringValue"] == "u-1"
    assert user_fields["name"]["stringValue"] == "Lukas"
    client_fields = fields["client"]["mapValue"]["fields"]
    assert client_fields["name"]["stringValue"] == "Planning"
    assert client_fields["id"]["stringValue"]


def test_resumable_upload_chunks_and_401_retry(monkeypatch):
    api = _make_wt_api(monkeypatch)
    payload = b"A" * (UPLOAD_CHUNK_SIZE + 500)
    calls = []

    def fake_post(url, headers=None, data=None):
        calls.append((url, dict(headers or {}), data))
        if len(calls) == 1:
            return _make_resp(401)
        if len(calls) == 2:
            assert "name=accounts/acc-123/slides/p%201/my%20file.pptx" in url
            assert headers["X-Goog-Upload-Protocol"] == "resumable"
            assert headers["X-Goog-Upload-Command"] == "start"
            assert headers["X-Goog-Upload-Header-Content-Length"] == str(len(payload))
            return _make_resp(200, headers={"x-goog-upload-url": "https://upload.example/session"})
        if len(calls) == 3:
            assert headers["X-Goog-Upload-Command"] == "upload"
            assert headers["X-Goog-Upload-Offset"] == "0"
            assert len(data) == UPLOAD_CHUNK_SIZE
            return _make_resp(200)
        assert headers["X-Goog-Upload-Command"] == "upload, finalize"
        assert headers["X-Goog-Upload-Offset"] == str(UPLOAD_CHUNK_SIZE)
        assert len(data) == 500
        return _make_resp(200, {"name": "finalized"})

    with patch.object(api, "get_firebase_id_token", side_effect=["tok1", "tok2", "tok2"]) as mock_tok, \
         patch("worshiptools_api.requests.post", side_effect=fake_post):
        res = api._upload_to_firebase_storage(
            "accounts/acc-123/slides/p 1/my file.pptx",
            payload,
            content_type="application/octet-stream",
        )

    assert res == {"name": "finalized"}
    assert mock_tok.call_count == 2
    assert calls[0][1]["Authorization"] == "Firebase tok1"
    assert calls[1][1]["Authorization"] == "Firebase tok2"


def test_resumable_upload_cancels_on_mid_failure(monkeypatch):
    api = _make_wt_api(monkeypatch)
    commands = []

    def fake_post(url, headers=None, data=None):
        commands.append(headers.get("X-Goog-Upload-Command"))
        if len(commands) == 1:
            return _make_resp(200, headers={"X-Goog-Upload-URL": "https://upload.example/cancel-me"})
        if len(commands) == 2:
            return _make_resp(500)
        return _make_resp(200)

    with patch("worshiptools_api.requests.post", side_effect=fake_post):
        with pytest.raises(RuntimeError, match="HTTP 500"):
            api._upload_to_firebase_storage("accounts/acc-123/file.bin", b"hello")

    assert commands == ["start", "upload, finalize", "cancel"]


def test_check_storage_quota(monkeypatch):
    api = _make_wt_api(monkeypatch)

    with patch.object(api, "get_storage_stats", return_value={"used_bytes": 900, "quota_bytes": 1000}):
        api._check_storage_quota(100)
        with pytest.raises(ValueError, match="quota exceeded"):
            api._check_storage_quota(101)

    with patch.object(api, "get_storage_stats", return_value={"used_bytes": None, "quota_bytes": 1000}):
        api._check_storage_quota(5000)


def test_upload_media_presentation_pdf_omits_raw_pdf_and_fileurl(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Mia"})
    jpeg = _make_jpeg_bytes()

    uploaded_paths = []
    patched_payload = {}

    def fake_upload(object_path, data_bytes, content_type="application/octet-stream", bucket=None):
        uploaded_paths.append((object_path, content_type))
        return {}

    def fake_patch(url, headers=None, json=None):
        patched_payload["json"] = json
        return _make_resp(200, {"ok": True})

    def fake_subproc(cmd, **kwargs):
        # Simulate pdftoppm creating slide-1.jpg in the temp dir (last arg is .../slide)
        prefix = cmd[-1]
        with open(f"{prefix}-1.jpg", "wb") as f:
            f.write(jpeg)
        return SimpleNamespace(returncode=0)

    with patch("shutil.which", return_value="/usr/bin/pdftoppm"), \
         patch("subprocess.run", side_effect=fake_subproc), \
         patch.object(api, "_check_storage_quota") as mock_quota, \
         patch.object(api, "_upload_to_firebase_storage", side_effect=fake_upload), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        info = api.upload_media_presentation("Canva.pdf", b"%PDF-1.7 fake pdf", media_id="pres-pdf-1")

    assert info["id"] == "pres-pdf-1"
    assert info["slides"] == 1
    assert mock_quota.called
    # Must NOT upload the raw .pdf file
    assert all(not path.endswith(".pdf") for path, _ in uploaded_paths)
    assert len(uploaded_paths) == 2
    assert any(path.endswith(".jpg") and not path.endswith("_thumbnail.jpg") for path, _ in uploaded_paths)
    assert any(path.endswith("_thumbnail.jpg") for path, _ in uploaded_paths)

    ext_fields = patched_payload["json"]["fields"]["data"]["mapValue"]["fields"]["external"]["mapValue"]["fields"]
    assert ext_fields == {"source": {"stringValue": "pdf"}}
    assert patched_payload["json"]["fields"]["user"]["mapValue"]["fields"]["name"]["stringValue"] == "Mia"


def test_upload_media_presentation_pptx_extracts_notes_and_skips_legacy_cache(monkeypatch, tmp_path):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-9", "firstName": "Alex"})
    monkeypatch.setenv("APPDATA", str(tmp_path))
    legacy_dir = tmp_path / "WorshipTools Library" / "acc-123"
    legacy_dir.mkdir(parents=True)

    pptx_bytes = _make_synthetic_pptx()
    jpeg = _make_jpeg_bytes()
    uploaded_paths = []
    patched_payload = {}

    def fake_upload(object_path, data_bytes, content_type="application/octet-stream", bucket=None):
        uploaded_paths.append(object_path)
        return {}

    def fake_patch(url, headers=None, json=None):
        patched_payload["json"] = json
        return _make_resp(200, {"ok": True})

    def fake_subproc(cmd, **kwargs):
        if "pdftoppm" in str(cmd[0]):
            prefix = cmd[-1]
            with open(f"{prefix}-1.jpg", "wb") as f:
                f.write(jpeg)
            with open(f"{prefix}-2.jpg", "wb") as f:
                f.write(jpeg)
        else:
            outdir = cmd[cmd.index("--outdir") + 1]
            with open(os.path.join(outdir, "input.pdf"), "wb") as f:
                f.write(b"%PDF")
        return SimpleNamespace(returncode=0)

    def fake_which(name):
        if name in ("soffice", "libreoffice"):
            return "/usr/bin/soffice"
        if name == "pdftoppm":
            return "/usr/bin/pdftoppm"
        return None

    with patch("os.name", "posix"), \
         patch("shutil.which", side_effect=fake_which), \
         patch("subprocess.run", side_effect=fake_subproc), \
         patch.object(api, "_check_storage_quota"), \
         patch.object(api, "_upload_to_firebase_storage", side_effect=fake_upload), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        api.upload_media_presentation("Deck.pptx", pptx_bytes, media_id="pres-pptx-1")

    assert "accounts/acc-123/slides/pres-pptx-1/Deck.pptx" in uploaded_paths
    assert len(uploaded_paths) == 5  # 1 pptx + 2 jpg + 2 thumbnails
    assert list(legacy_dir.iterdir()) == []  # No legacy cache write

    data_fields = patched_payload["json"]["fields"]["data"]["mapValue"]["fields"]
    ext_fields = data_fields["external"]["mapValue"]["fields"]
    assert ext_fields["source"]["stringValue"] == "powerpoint"
    assert ext_fields["fileURL"]["stringValue"] == "presenter://accounts/acc-123/slides/pres-pptx-1/Deck.pptx"

    slides_vals = data_fields["slides"]["arrayValue"]["values"]
    assert slides_vals[0]["mapValue"]["fields"]["slide_notes"]["stringValue"] == "First note"
    assert slides_vals[1]["mapValue"]["fields"]["slide_notes"]["stringValue"] == "Line A\nLine B"


# ---------------------------------------------------------------------------
# 2. SetlistSyncDomain tests
# ---------------------------------------------------------------------------

def test_parse_wt_cues_reads_song_meta_by_cue_id_with_fallback():
    ct_mock = MagicMock()
    ct_mock.request.return_value = {"arrangements": [{"id": 77}]}
    domain = SetlistSyncDomain(ct_mock, MagicMock(), MagicMock(), {})

    cues = [
        {
            "mapValue": {
                "fields": {
                    "cue_id": {"stringValue": "cue-1"},
                    "displayName": {"stringValue": "Song A"},
                    "cue_type": {"stringValue": ""},
                    "cue_foreground": {"mapValue": {"fields": {"type": {"stringValue": "text"}, "text": {"stringValue": "wt-song-1"}}}},
                }
            }
        },
        {
            "mapValue": {
                "fields": {
                    "cue_id": {"stringValue": "cue-2"},
                    "displayName": {"stringValue": "Song B"},
                    "cue_type": {"stringValue": ""},
                    "cue_foreground": {"mapValue": {"fields": {"type": {"stringValue": "text"}, "text": {"stringValue": "wt-song-2"}}}},
                }
            }
        },
    ]
    song_meta = {
        "cue-1": {"mapValue": {"fields": {"key": {"stringValue": "Eb"}, "notes": {"stringValue": "capo 3"}}}},
        "wt-song-1": {"mapValue": {"fields": {"key": {"stringValue": "WRONG"}}}},
        "wt-song-2": {"mapValue": {"fields": {"key": {"stringValue": "G"}, "notes": {"stringValue": "legacy"}}}},
    }

    items = domain._parse_wt_cues_to_ct_items(cues, song_meta, {"wt-song-1": "10", "wt-song-2": "20"})
    assert items[0]["note"] == "Tonart: Eb"
    assert items[1]["note"] == "Tonart: G"


def test_push_ct_agenda_to_wt_stamps_metadata_and_retries_401(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-5", "firstName": "Sarah"})
    domain = SetlistSyncDomain(MagicMock(), api, MagicMock(), {})

    existing_doc = {"fields": {"data": {"mapValue": {"fields": {"cues": {"arrayValue": {"values": []}}}}}}}
    ct_items = [
        {"title": "Amazing Grace", "type": "song", "songId": 12},
        {"title": "Predigt", "type": "text"},
    ]

    patch_calls = []

    def fake_patch(url, headers=None, json=None):
        patch_calls.append((headers["Authorization"], json))
        if len(patch_calls) == 1:
            return _make_resp(401)
        return _make_resp(200, json)

    with patch.object(api, "get_firebase_id_token", side_effect=["expired", "fresh"]), \
         patch("sync.domains.setlist.requests.patch", side_effect=fake_patch):
        domain._push_ct_agenda_to_wt("srv-1", ct_items, existing_doc, {"12": "wt-song-12"})

    assert len(patch_calls) == 2
    assert patch_calls[0][0] == "Bearer expired"
    assert patch_calls[1][0] == "Bearer fresh"
    sent = patch_calls[1][1]
    assert sent["fields"]["user"]["mapValue"]["fields"]["name"]["stringValue"] == "Sarah"
    assert sent["fields"]["client"]["mapValue"]["fields"]["name"]["stringValue"] == "Presenter 2026.1.15"
    cues = sent["fields"]["data"]["mapValue"]["fields"]["cues"]["arrayValue"]["values"]
    song_fields = cues[0]["mapValue"]["fields"]
    assert song_fields["cue_name"]["stringValue"] == "Amazing Grace"
    assert "order" in song_fields["cue_foreground"]["mapValue"]["fields"]
    text_fields = cues[1]["mapValue"]["fields"]
    assert text_fields["cue_name"]["stringValue"] == "Predigt"


# ---------------------------------------------------------------------------
# 3. PresenterLiveMonitor & Flask route tests
# ---------------------------------------------------------------------------

def test_chunk_assembler_multi_and_unchunked():
    asm = ChunkAssembler()
    assert asm.feed("ch", "client-event", {"plain": 1}) == {"plain": 1}

    raw = json.dumps({"hello": "world"})
    assert asm.feed("ch", "client-event", {"id": "c1", "i": 1, "total": 2, "chunk": raw[8:]}) is None
    assert asm.feed("ch", "client-event", {"id": "c1", "i": 0, "total": 2, "chunk": raw[:8]}) == {"hello": "world"}


@pytest.mark.parametrize(
    "fg_type,bg_type,expected_type",
    [
        ("text", "media", "song"),
        ("slides", "", "presentation"),
        ("presentation", "", "presentation"),
        ("googleSlides", "", "presentation"),
        ("bible", "media", "bible"),
        ("", "media", "media"),
        ("", "web", "web"),
        ("", "webVid", "web_video"),
        ("", "liveVid", "live_video"),
        ("", "sslvid", "lyric_video"),
        ("", "color", "color"),
        ("", "inherit", "blank"),
        ("", "", "blank"),
    ],
)
def test_classify_client_event_all_types(fg_type, bg_type, expected_type):
    cue_id = "11111111-2222-3333-4444-555555555555"
    slide_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    slide_ref = f"{cue_id}-{slide_id}-slide-2"

    ev = {
        "presenterVersion": "2026.1.15",
        "cuelist": {"id": "svc-1", "name": "Sunday"},
        "current_cue": {
            "id": cue_id,
            "name": "Test Item",
            "foreground": {"type": fg_type, "text": "song-1" if fg_type == "text" else "", "presentation": "pres-1" if fg_type in ("slides", "presentation", "googleSlides") else ""},
            "background": {"type": bg_type, "media": "med-1" if bg_type == "media" else "", "data": {"url": "https://example.org"} if bg_type == "web" else {}},
        },
        "current_slide": {"id": slide_ref},
    }
    slides_ev = {
        "cue": cue_id,
        "slides": [
            {"id": f"{cue_id}-first-slide-1", "title": "Intro", "content": "A"},
            {"id": slide_ref, "title": "Verse 1", "content": "Amazing grace", "notes": "[G]Amazing", "songKey": "G"},
        ],
    }

    parsed = parse_slide_identifier(slide_ref, cue_id=cue_id)
    assert parsed == {"id": slide_ref, "slide_id": slide_id, "number": 2}

    res = classify_client_event(ev, slides_event=slides_ev, presentation_source="pdf" if fg_type == "slides" else None)
    assert res["is_live"] is True
    assert res["slide_type"] == expected_type
    if fg_type == "googleSlides":
        assert res["presentation_source"] == "google_slides"
        assert res["current_cue"]["presentation_id"] == "pres-1"
    assert res["current_slide"]["number"] == 2
    assert res["current_slide"]["total"] == 2
    assert res["current_slide"]["title"] == "Verse 1"
    assert res["current_slide"]["song_key"] == "G"


def test_classify_client_event_cleared_screen():
    res = classify_client_event({"current_cue": {"id": "c1", "name": "Song", "foreground": {"type": "text"}, "background": {"type": ""}}})
    assert res["is_live"] is False
    assert res["slide_type"] == "song"
    assert res["current_slide"] is None


def test_monitor_presence_discovery_activation_and_removal(monkeypatch):
    api = _make_wt_api(monkeypatch)
    auth_calls = []

    def fake_auth(payload):
        auth_calls.append(payload)
        return {"auth": f"key:sig-{payload['channel_name']}"}

    api.authorize_pusher_channel = MagicMock(side_effect=fake_auth)
    mon = PresenterLiveMonitor(api)

    sent_frames = []
    mon._ws = SimpleNamespace(send=lambda raw: sent_frames.append(json.loads(raw)), close=lambda: None)

    # 1. Connection established
    mon._handle_message(json.dumps({"event": "pusher:connection_established", "data": json.dumps({"socket_id": "99.1"})}))
    assert any(f["event"] == "pusher:subscribe" and f["data"]["channel"] == "presence-acc-123" for f in sent_frames)

    # Verify auth payload safety rules
    acc_auth = auth_calls[0]
    assert acc_auth["client"] == "1.0.0"
    assert acc_auth["discoverable"] is False
    assert "event" in acc_auth["events"].split(",")

    # 2. Presence lists self, non-presenter client, and one desktop Presenter
    mon._handle_message(
        json.dumps(
            {
                "event": "pusher_internal:subscription_succeeded",
                "channel": "presence-acc-123",
                "data": json.dumps(
                    {
                        "presence": {
                            "hash": {
                                mon.listener_machine_id: {"client": "wePresenterRemote", "discoverable": "false"},
                                "other-charts": {"client": "weMusicStand", "discoverable": "false"},
                                "pc-foh": {"client": "weDesktop", "discoverable": "true", "machineName": "FOH-PC"},
                            }
                        }
                    }
                ),
            }
        )
    )
    subs = [f["data"]["channel"] for f in sent_frames if f["event"] == "pusher:subscribe"]
    assert "presence-acc-123.pc-foh" in subs
    assert "private-acc-123.pc-foh" in subs
    assert "private-acc-123.other-charts" not in subs

    # 3. Both machine channels subscribed -> triggers client-command activate
    mon._handle_message(json.dumps({"event": "pusher_internal:subscription_succeeded", "channel": "presence-acc-123.pc-foh", "data": "{}"}))
    assert not any(f["event"] == "client-command" for f in sent_frames)
    mon._handle_message(json.dumps({"event": "pusher_internal:subscription_succeeded", "channel": "private-acc-123.pc-foh", "data": "{}"}))
    assert any(
        f["event"] == "client-command"
        and f["channel"] == "private-acc-123.pc-foh"
        and f["data"] == {"action": "activate"}
        for f in sent_frames
    )

    # 4. Chunked client-event arrives
    ev_str = json.dumps(
        {
            "presenterVersion": "2026.1.15",
            "current_cue": {"id": "cue-1", "name": "Welcome", "foreground": {"type": "slides", "presentation": "pres-1"}, "background": {"type": ""}},
            "current_slide": {"id": "cue-1-s1-slide-1"},
        }
    )
    with patch.object(api, "get_firestore_document", return_value={"fields": {"data": {"mapValue": {"fields": {"external": {"mapValue": {"fields": {"source": {"stringValue": "pdf"}}}}}}}}}):
        mon._handle_message(json.dumps({"event": "client-event", "channel": "private-acc-123.pc-foh", "data": json.dumps({"id": "e1", "i": 0, "total": 2, "chunk": ev_str[:40]})}))
        mon._handle_message(json.dumps({"event": "client-event", "channel": "private-acc-123.pc-foh", "data": json.dumps({"id": "e1", "i": 1, "total": 2, "chunk": ev_str[40:]})}))
        state = mon.get_state(include_raw=True)

    assert state["presenter_online"] is True
    assert state["is_live"] is True
    assert state["slide_type"] == "presentation"
    assert state["presentation_source"] == "pdf"
    assert state["raw"]["client_event"]["presenterVersion"] == "2026.1.15"

    # 5. Presenter disconnects -> marked offline
    mon._handle_message(json.dumps({"event": "pusher_internal:member_removed", "channel": "presence-acc-123", "data": json.dumps({"user_id": "pc-foh"})}))
    offline_state = mon.get_state()
    assert offline_state["presenter_online"] is False
    assert offline_state["slide_type"] == "offline"


def test_flask_live_state_endpoint_auth_and_payload(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "secret-key")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    if "main" in sys.modules:
        main_mod = importlib.reload(sys.modules["main"])
    else:
        main_mod = importlib.import_module("main")

    client = main_mod.app.test_client()

    # Unauthorized without key
    r_unauth = client.get("/api/live/state")
    assert r_unauth.status_code == 401

    fake_state = {
        "connected": True,
        "pusher_state": "connected",
        "presenter_online": True,
        "is_live": True,
        "slide_type": "song",
    }
    with patch.object(main_mod.live_monitor, "ensure_started") as mock_start, \
         patch.object(main_mod.live_monitor, "wait_until_connected", return_value=True), \
         patch.object(main_mod.live_monitor, "get_state", side_effect=[{"connected": True}, fake_state]):
        r_ok = client.get("/api/live/state", headers={"Authorization": "Bearer secret-key"})

    assert r_ok.status_code == 200
    body = r_ok.get_json()
    assert body["success"] is True
    assert body["slide_type"] == "song"
    mock_start.assert_called_once()


def test_get_pusher_token_authenticates_via_stage_and_caches(monkeypatch):
    monkeypatch.delenv("WORSHIPTOOLS_PUSHER_TOKEN", raising=False)
    api = _make_wt_api(monkeypatch)
    tok1 = _make_jwt(3600)
    tok2 = _make_jwt(3600)

    with patch.object(
        api,
        "_authenticate_web_oauth",
        side_effect=[(tok1, "ref-1"), (tok2, "ref-2")],
    ) as mock_oauth:
        first = api.get_pusher_token()
        second = api.get_pusher_token()
        assert first == tok1
        assert second == tok1
        mock_oauth.assert_called_once_with("https://stage.worshiptools.com/auth/login", label="pusher")
        assert api.pusher_refresh_token == "ref-1"

        # Expired cached token triggers refresh
        api.pusher_token = _make_jwt(-10)
        third = api.get_pusher_token()
        assert third == tok2
        assert mock_oauth.call_count == 2
        assert api.pusher_refresh_token == "ref-2"


def test_request_pusher_retries_401_only_when_token_was_cached(monkeypatch):
    monkeypatch.delenv("WORSHIPTOOLS_PUSHER_TOKEN", raising=False)
    api = _make_wt_api(monkeypatch)

    def _make_http_resp(status, json_data):
        r = requests.Response()
        r.status_code = status
        r.url = f"{api.base_url}/account/{api.account_id}/pusher"
        r._content = json.dumps(json_data).encode("utf-8")
        r.headers["Content-Type"] = "application/json"
        return r

    # Case 1: Cached token rejected with 401 -> refreshes pusher token once (never calls _authenticate) and succeeds
    cached_tok = _make_jwt(3600)
    fresh_tok = _make_jwt(3600)
    api.pusher_token = cached_tok
    api._authenticate = MagicMock()
    api._authenticate_web_oauth = MagicMock(return_value=(fresh_tok, "ref-fresh"))
    api.session.request = MagicMock(
        side_effect=[
            _make_http_resp(401, {"error": {"status": 401, "message": "Expired"}}),
            _make_http_resp(200, {"APP_KEY": "k", "CLUSTER": "eu", "NAME": "EU"}),
        ]
    )

    cfg = api.get_pusher_config()
    assert cfg["CLUSTER"] == "eu"
    api._authenticate.assert_not_called()
    api._authenticate_web_oauth.assert_called_once_with("https://stage.worshiptools.com/auth/login", label="pusher")
    assert api.session.request.call_count == 2
    assert api.session.request.call_args_list[0].kwargs["headers"]["Authorization"] == f"Bearer {cached_tok}"
    assert api.session.request.call_args_list[1].kwargs["headers"]["Authorization"] == f"Bearer {fresh_tok}"

    # Case 2: Freshly fetched token rejected with 401 -> raises HTTPError without a second re-auth
    api.pusher_token = None
    api._authenticate_web_oauth.reset_mock()
    api._authenticate_web_oauth.return_value = (_make_jwt(3600), "ref-2")
    api.session.request = MagicMock(
        return_value=_make_http_resp(401, {"error": {"status": 401, "message": "Missing required scope."}})
    )

    with pytest.raises(requests.HTTPError):
        api.get_pusher_config()
    assert api._authenticate_web_oauth.call_count == 1
    assert api.session.request.call_count == 1
    api._authenticate.assert_not_called()


def test_authenticate_web_oauth_does_not_clear_main_session_cookies(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api.session.cookies.set("existing_cookie", "keep-me", domain="www.worshiptools.com")

    mock_auth_session = MagicMock()
    mock_auth_session.headers = {}
    mock_auth_session.cookies = {"weAuthToken": "new-stage-token", "weAuthRefresh": "new-stage-refresh"}
    r1 = _make_resp(302, headers={"Location": "https://auth.worshiptools.com/authorize?state=s"})
    r2 = _make_resp(200)
    r2.url = "https://auth.worshiptools.com/login"
    r3 = _make_resp(302, headers={"Location": "https://stage.worshiptools.com/auth/callback?code=abc"})
    r3.url = "https://auth.worshiptools.com/login"
    r4 = _make_resp(200)
    mock_auth_session.get.side_effect = [r1, r2, r4]
    mock_auth_session.post.return_value = r3

    with patch("worshiptools_api.requests.Session", return_value=mock_auth_session):
        tok, rtok = api._authenticate_web_oauth("https://stage.worshiptools.com/auth/login", label="pusher")

    assert tok == "new-stage-token"
    assert rtok == "new-stage-refresh"
    assert api.session.cookies.get("existing_cookie") == "keep-me"
    mock_auth_session.close.assert_called_once()


def test_monitor_slow_backoff_on_401(monkeypatch):
    api = _make_wt_api(monkeypatch)
    resp = requests.Response()
    resp.status_code = 401
    resp.url = f"{api.base_url}/account/{api.account_id}/pusher"
    resp._content = b'{"error":{"status":401,"message":"Missing required scope."}}'
    err = requests.HTTPError("401 Client Error: Unauthorized", response=resp)

    api.get_pusher_config = MagicMock(side_effect=err)
    mon = PresenterLiveMonitor(api)

    waits = []

    def fake_wait(timeout=None):
        waits.append(timeout)
        mon._stop_event.set()
        return True

    mon._stop_event.wait = fake_wait
    mon._run_loop()

    assert len(waits) == 1
    assert waits[0] >= 30.0
    state = mon.get_state()
    assert state["connected"] is False
    assert state["pusher_state"] == "error"
    assert "Missing required scope." in state["last_error"]


def test_clean_slide_notes_strips_empty_chord_style():
    cue_id = "c1"
    slide_ref = "c1-s1-slide-1"
    ev = {
        "current_cue": {"id": cue_id, "name": "Song", "foreground": {"type": "text"}, "background": {"type": ""}},
        "current_slide": {"id": slide_ref},
    }
    boilerplate_notes = '<div class="chord-sheet"></div>\n<style>.wtSongPage { color: red; }</style>'
    slides_empty = {"cue": cue_id, "slides": [{"id": slide_ref, "title": "V1", "content": "Hi", "notes": boilerplate_notes}]}
    res_empty = classify_client_event(ev, slides_event=slides_empty)
    assert res_empty["current_slide"]["notes"] is None

    slides_text = {"cue": cue_id, "slides": [{"id": slide_ref, "title": "V1", "content": "Hi", "notes": "<style>p{}</style><p>Capo 2 &amp; slow</p>"}]}
    res_text = classify_client_event(ev, slides_event=slides_text)
    assert res_text["current_slide"]["notes"] == "Capo 2 & slow"


def test_monitor_send_command_and_subscriber_wakeup(monkeypatch):
    api = _make_wt_api(monkeypatch)
    mon = PresenterLiveMonitor(api)
    sent_frames = []
    mon._ws = SimpleNamespace(send=lambda raw: sent_frames.append(json.loads(raw)), close=lambda: None)

    # Offline -> RuntimeError
    with pytest.raises(RuntimeError):
        mon.send_command("next")

    # Register online machine and seed cuelist/slides
    sub_q = mon.subscribe_updates()
    mon._machines["pc-1"] = {"id": "pc-1", "name": "FOH"}
    mon._machine_states["pc-1"] = {
        "client_event": {"current_cue": {"id": "cue-1"}},
        "cuelist_event": [{"id": "cue-1", "name": "Intro", "type": "slides"}, {"id": "cue-2", "name": "Song 1", "type": "text"}],
        "slides_event": {"cue": "cue-1", "slides": [{"id": "cue-1-s1-slide-1", "title": "S1"}, {"id": "cue-1-s2-slide-2", "title": "S2"}]},
        "updated_at": "2026-12-16T15:00:00Z",
    }

    assert mon.send_command("next")["command"] == {"action": "next"}
    assert mon.send_command("previous")["command"] == {"action": "previous"}
    assert mon.send_command("clearScreen", {"layer": "all"})["command"] == {"action": "clearScreen"}
    assert mon.send_command("clearScreen", {"layer": "foreground"})["command"] == {"action": "clearScreen", "keepBackground": True}
    assert mon.send_command("clearScreen", {"layer": "background"})["command"] == {"action": "clearScreen", "keepForeground": True}
    assert mon.send_command("fireCue", {"id": "cue-9"})["command"] == {"action": "fireCue", "id": "cue-9"}
    assert mon.send_command("fireCue", {"index": 2})["command"] == {"action": "fireCue", "id": "cue-2"}
    assert mon.send_command("fireSlide", {"id": "custom-s"})["command"] == {"action": "fireSlide", "id": "custom-s"}
    assert mon.send_command("fireSlide", {"number": 2})["command"] == {"action": "fireSlide", "id": "cue-1-s2-slide-2"}
    assert mon.send_command("alert", {"value": "Nursery 2"})["command"] == {"action": "alert", "value": "Nursery 2"}
    assert mon.send_command("stageAlert", {"value": "Wrap up"})["command"] == {"action": "stageAlert", "value": "Wrap up"}

    with pytest.raises(ValueError):
        mon.send_command("logout")
    with pytest.raises(ValueError):
        mon.send_command("unknownCmd")

    # Lightweight cuelist_items / current_cue_slides included in get_state()
    state = mon.get_state()
    assert len(state["cuelist_items"]) == 2
    assert state["cuelist_items"][1]["name"] == "Song 1"
    assert len(state["current_cue_slides"]) == 2
    assert state["current_cue_slides"][1]["number"] == 2

    # Subscriber wakes up on client-event
    mon._handle_message(json.dumps({
        "event": "client-event",
        "channel": "private-acc-123.pc-1",
        "data": json.dumps({"current_cue": {"id": "cue-1", "foreground": {"type": "text"}}}),
    }))
    assert sub_q.get_nowait() is True
    mon.unsubscribe_updates(sub_q)


def test_flask_live_command_and_stream_endpoints(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "secret-key")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    if "main" in sys.modules:
        main_mod = importlib.reload(sys.modules["main"])
    else:
        main_mod = importlib.import_module("main")

    client = main_mod.app.test_client()
    hdr = {"Authorization": "Bearer secret-key"}

    assert client.post("/api/live/command", json={"action": "next"}).status_code == 401
    assert client.get("/api/live/stream").status_code == 401

    with patch.object(main_mod.live_monitor, "ensure_started"), \
         patch.object(main_mod.live_monitor, "wait_until_connected", return_value=True), \
         patch.object(main_mod.live_monitor, "get_state", return_value={"connected": True, "slide_type": "song"}):
        with patch.object(main_mod.live_monitor, "send_command", return_value={"machine_id": "pc-1", "command": {"action": "next"}}):
            r_ok = client.post("/api/live/command", json={"action": "next"}, headers=hdr)
            assert r_ok.status_code == 200
            assert r_ok.get_json()["success"] is True

        with patch.object(main_mod.live_monitor, "send_command", side_effect=ValueError("Unsupported or disallowed action: logout")):
            r_bad = client.post("/api/live/command", json={"action": "logout"}, headers=hdr)
            assert r_bad.status_code == 400

        with patch.object(main_mod.live_monitor, "send_command", side_effect=RuntimeError("No Presenter desktop machine is currently online.")):
            r_off = client.post("/api/live/command", json={"action": "next"}, headers=hdr)
            assert r_off.status_code == 409

        r_sse = client.get("/api/live/stream", headers=hdr, buffered=False)
        assert r_sse.status_code == 200
        assert r_sse.mimetype == "text/event-stream"
        first_chunk = next(r_sse.response).decode("utf-8")
        assert first_chunk.startswith("event: state\ndata: ")
        payload = json.loads(first_chunk.split("data: ", 1)[1].strip())
        assert payload["success"] is True
        assert payload["slide_type"] == "song"
        r_sse.close()


# ---------------------------------------------------------------------------
# 4. FirestoreSyncListener & WebChannelFrameParser tests
# ---------------------------------------------------------------------------

def test_webchannel_frame_parser_chunks_utf8_and_emoji():
    parser = WebChannelFrameParser()

    payload1 = json.dumps([[1, [{"targetChange": {"targetChangeType": "CURRENT", "targetIds": [2]}}]]], ensure_ascii=False)
    # Include umlauts and astral emoji (U+1F3B5 is 2 UTF-16 code units, 1 Python char)
    payload2 = json.dumps([[2, [{"documentChange": {"title": "Freue dich, Welt! 🎵"}}]]], ensure_ascii=False)
    utf16_len2 = len(payload2.encode("utf-16-le")) // 2

    raw = f"{len(payload1)}\n{payload1}\r\n{utf16_len2}\n{payload2}"

    # Feed in small chunks across frame boundaries and inside multi-byte text
    collected = []
    for i in range(0, len(raw), 11):
        collected.extend(parser.feed(raw[i:i + 11]))

    assert len(collected) == 2
    assert collected[0][0] == 1
    assert collected[0][1][0]["targetChange"]["targetChangeType"] == "CURRENT"
    assert collected[1][0] == 2
    assert collected[1][1][0]["documentChange"]["title"] == "Freue dich, Welt! 🎵"
    assert parser.last_aid == 2


def test_firestore_listener_suppresses_initial_snapshot_and_debounces_changes(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api.get_write_metadata = MagicMock(return_value={"client": {"id": "our-api-client", "name": "Presenter"}})

    triggered = []
    listener = FirestoreSyncListener(
        api,
        on_change=lambda info: triggered.append(info),
        debounce_seconds=0.05,
    )

    # Initial doc before CURRENT must be ignored
    listener._handle_listen_event({
        "documentChange": {
            "document": {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/cuelists/svc-1",
                "fields": {"client": {"mapValue": {"fields": {"id": {"stringValue": "presenter-pc"}}}}},
            },
            "targetIds": [2],
        }
    })
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [2]}})
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [4]}})
    assert listener.wait_until_ready(timeout=0.5) is True
    assert listener.get_status()["changes_detected"] == 0
    assert triggered == []

    # Rapid post-CURRENT edits coalesce into a single trigger
    listener._handle_listen_event({
        "documentChange": {
            "document": {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/cuelists/svc-2",
                "fields": {"client": {"mapValue": {"fields": {"id": {"stringValue": "presenter-pc"}}}}},
            },
            "targetIds": [2],
        }
    })
    listener._handle_listen_event({
        "documentDelete": {
            "document": "projects/p/databases/(default)/documents/accounts/acc-123/songs/song-9",
            "removedTargetIds": [4],
        }
    })
    time.sleep(0.18)
    assert len(triggered) == 1
    assert triggered[0]["collections"] == ["cuelists", "songs"]
    assert triggered[0]["trigger"] == "firestore:cuelists,songs"
    assert listener.get_status()["syncs_triggered"] == 1
    assert listener.get_status()["changes_detected"] == 2
    listener.stop()


def test_firestore_listener_ignores_own_client_writes(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api.get_write_metadata = MagicMock(return_value={"client": {"id": "our-api-client", "name": "Presenter"}})

    triggered = []
    listener = FirestoreSyncListener(api, on_change=lambda info: triggered.append(info), debounce_seconds=0.05)
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [2, 4]}})

    # Own write -> ignored
    listener._handle_listen_event({
        "documentChange": {
            "document": {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/cuelists/svc-self",
                "fields": {"client": {"mapValue": {"fields": {"id": {"stringValue": "our-api-client"}}}}},
            },
            "targetIds": [2],
        }
    })
    # External write -> triggers
    listener._handle_listen_event({
        "documentChange": {
            "document": {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/cuelists/svc-ext",
                "fields": {"client": {"mapValue": {"fields": {"id": {"stringValue": "other-presenter"}}}}},
            },
            "targetIds": [2],
        }
    })
    time.sleep(0.15)
    status = listener.get_status()
    assert status["self_writes_ignored"] == 1
    assert status["changes_detected"] == 1
    assert len(triggered) == 1
    assert triggered[0]["documents"] == ["cuelists/svc-ext"]
    listener.stop()


def test_firestore_listener_resume_token_and_reset(monkeypatch):
    api = _make_wt_api(monkeypatch)
    mock_session = MagicMock()
    handshake_resp = requests.Response()
    handshake_resp.status_code = 200
    handshake_resp.headers["X-HTTP-Session-Id"] = "gs-123"
    handshake_resp._content = b'30\n[[0,["c","SID_ABC","",8,15]]]\n'
    mock_session.post.return_value = handshake_resp

    listener = FirestoreSyncListener(api, on_change=lambda _info: None, session=mock_session)
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [2], "resumeToken": "tok-cuelists"}})
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [4], "resumeToken": "tok-songs"}})

    sid, gs = listener._open_channel("fb-jwt")
    assert sid == "SID_ABC"
    assert gs == "gs-123"
    sent_data = mock_session.post.call_args.kwargs["data"]
    req0 = json.loads(sent_data["req0___data__"])
    req1 = json.loads(sent_data["req1___data__"])
    assert req0["addTarget"]["resumeToken"] == "tok-cuelists"
    assert req1["addTarget"]["resumeToken"] == "tok-songs"

    # Delta right after reconnect still triggers because target stayed in _ever_reached_current
    listener._handle_listen_event({"targetChange": {"targetChangeType": "RESET", "targetIds": [2]}})
    assert 2 not in listener._ever_reached_current
    assert 2 not in listener._resume_tokens
    assert 4 in listener._ever_reached_current
    assert listener._resume_tokens[4] == "tok-songs"
    listener.stop()


def test_firestore_listener_defers_while_sync_running(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api.get_write_metadata = MagicMock(return_value={"client": {"id": "our-api-client"}})

    running = {"flag": True}
    triggered = []
    listener = FirestoreSyncListener(
        api,
        on_change=lambda info: triggered.append(info),
        debounce_seconds=0.05,
        is_sync_running=lambda: running["flag"],
    )
    listener._handle_listen_event({"targetChange": {"targetChangeType": "CURRENT", "targetIds": [2]}})
    listener._pending_collections.add("cuelists")
    listener._pending_docs.append("cuelists/svc-1")

    listener._fire_trigger()
    assert triggered == []
    assert listener._debounce_timer is not None
    # Cancel real 1s timer and fire once sync finishes
    listener._debounce_timer.cancel()
    running["flag"] = False
    listener._fire_trigger()
    assert len(triggered) == 1
    assert triggered[0]["collections"] == ["cuelists"]
    listener.stop()


def test_flask_sync_status_includes_firestore_listener(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "secret-key")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    if "main" in sys.modules:
        main_mod = importlib.reload(sys.modules["main"])
    else:
        main_mod = importlib.import_module("main")

    client = main_mod.app.test_client()
    r = client.get("/api/sync/status", headers={"Authorization": "Bearer secret-key"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["success"] is True
    assert "firestore_listener" in body
    assert body["firestore_listener"]["collections"] == ["cuelists", "songs"]


# ---------------------------------------------------------------------------
# Canva overwrite, cuelist auto-placement & Team Web Portal tests
# ---------------------------------------------------------------------------

def test_find_library_item_by_name_and_overwrite_image_and_presentation(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Alex"})

    page1 = {
        "documents": [
            {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/media/old-img-id",
                "fields": {
                    "name": {"stringValue": "title_freue dich welt.png"},
                    "mod": {"timestampValue": "2026-12-01T10:00:00Z"},
                },
            },
            {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/media/new-img-id",
                "fields": {
                    "name": {"stringValue": "Title_Freue dich Welt.JPG"},
                    "mod": {"timestampValue": "2026-12-10T10:00:00Z"},
                },
            },
        ],
        "nextPageToken": "tok-2",
    }
    page2 = {
        "documents": [
            {
                "name": "projects/p/databases/(default)/documents/accounts/acc-123/slides/existing-pres-id",
                "fields": {
                    "name": {"stringValue": "werbung_freue dich welt.pdf"},
                    "mod": {"timestampValue": "2026-12-12T08:00:00Z"},
                },
            },
        ],
    }

    get_calls = []

    def fake_get(url, headers=None, params=None):
        get_calls.append((url, params))
        if params and params.get("pageToken") == "tok-2":
            return _make_resp(200, page2)
        return _make_resp(200, page1)

    patch_calls = []

    def fake_patch(url, headers=None, json=None):
        patch_calls.append((url, json))
        return _make_resp(200, {"name": url})

    jpeg = _make_jpeg_bytes()

    with patch("worshiptools_api.requests.get", side_effect=fake_get), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch), \
         patch.object(api, "_check_storage_quota"), \
         patch.object(api, "_upload_to_firebase_storage", return_value={}):
        assert api.find_library_item_by_name("media", "Title_Freue dich Welt") == "new-img-id"
        img_res = api.upload_media_image("Title_Freue dich Welt", jpeg, overwrite=True)

        assert api.find_library_item_by_name("slides", "Werbung_Freue dich Welt.pdf") == "existing-pres-id"
        pres_res = api.upload_media_presentation("Werbung_Freue dich Welt.pdf", b"%PDF-1.7 fake", overwrite=True)

    assert img_res["id"] == "new-img-id"
    assert img_res["overwritten"] is True
    assert any(u.endswith("/media/new-img-id") for u, _ in patch_calls)

    assert pres_res["id"] == "existing-pres-id"
    assert pres_res["overwritten"] is True
    assert any(u.endswith("/slides/existing-pres-id") for u, _ in patch_calls)


def test_apply_canva_assets_to_cuelist_updates_existing_and_sets_8s_loop(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Alex"})

    raw_cues = [
        {"cue_id": "g1", "cue_type": "g", "cue_name": "Werbung", "displayName": "Werbung"},
        {
            "cue_id": "w1",
            "cue_name": "",
            "displayName": "Werbung_Old.pdf",
            "cue_foreground": {"type": "slides", "presentation": "old-p", "data": {}},
            "cue_background": {"type": ""},
        },
        {"cue_id": "g2", "cue_type": "g", "cue_name": "Main", "displayName": "Main"},
        {
            "cue_id": "t1",
            "cue_name": "",
            "displayName": "Title_Old",
            "cue_foreground": {"type": ""},
            "cue_background": {"type": "media", "media": "old-t", "data": {}},
            "thumbnail": "data:image/png;base64,stale",
        },
        {
            "cue_id": "s1",
            "cue_name": "",
            "displayName": "Song 1",
            "cue_foreground": {"type": "text", "text": "song-1"},
            "cue_background": {"type": "media", "media": "old-bg", "data": {}},
            "thumbnail": "data:image/png;base64,stale-song",
        },
        {
            "cue_id": "t2",
            "cue_name": "",
            "displayName": "Titel_Old2",
            "cue_foreground": {"type": ""},
            "cue_background": {"type": "media", "media": "old-t2", "data": {}},
        },
        {
            "cue_id": "s2",
            "cue_name": "",
            "displayName": "Song 2",
            "cue_foreground": {"type": "text", "text": "song-2"},
            "cue_background": {"type": ""},
        },
        {
            "cue_id": "p1",
            "cue_name": "",
            "displayName": "Predigt_Old",
            "cue_foreground": {"type": ""},
            "cue_background": {"type": "media", "media": "old-pr", "data": {}},
        },
        {"cue_id": "g3", "cue_type": "g", "cue_name": "Werbung", "displayName": "Werbung"},
        {
            "cue_id": "w2",
            "cue_name": "",
            "displayName": "Werbung_Old2.pdf",
            "cue_foreground": {"type": "slides", "presentation": "old-p2", "data": {}},
            "cue_background": {"type": ""},
        },
    ]

    doc = {
        "fields": {
            "name": {"stringValue": "Freue dich, Welt!"},
            "post": {"timestampValue": "2026-11-01T12:00:00Z"},
            "mod": {"timestampValue": "2026-12-01T12:00:00Z"},
            "data": {"mapValue": {"fields": {"cues": api._to_firestore_value(raw_cues)}}},
        }
    }

    captured = {}

    def fake_patch(url, headers=None, json=None):
        captured["json"] = json
        return _make_resp(200, {"ok": True})

    with patch("worshiptools_api.requests.get", return_value=_make_resp(200, doc)), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        summary = api.apply_canva_assets_to_cuelist(
            "svc-sunday",
            {
                "werbung": {"id": "new-werbung", "name": "Werbung_New.pdf"},
                "title": {"id": "new-title", "name": "Title_New"},
                "predigt": {"id": "new-predigt", "name": "Predigt_New"},
                "clear": {"id": "new-clear", "name": "Clear_New"},
            },
            auto_advance_seconds=8,
            auto_advance_loop=True,
            set_song_background=True,
        )

    assert summary["werbung_updated"] == 2
    assert summary["werbung_inserted"] == 0
    assert summary["title_updated"] == 2
    assert summary["predigt_updated"] == 1
    assert summary["songs_background_updated"] == 2
    assert summary["auto_advance_seconds"] == 8
    assert summary["auto_advance_loop"] is True

    # Preserve post timestamp
    assert captured["json"]["fields"]["post"]["timestampValue"] == "2026-11-01T12:00:00Z"

    updated_cues = api._from_firestore_value(captured["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    for w_cue in (updated_cues[1], updated_cues[9]):
        assert w_cue["displayName"] == "Werbung"
        assert w_cue["cue_name"] == "Werbung"
        assert w_cue["cue_foreground"]["type"] == "slides"
        assert w_cue["cue_foreground"]["presentation"] == "new-werbung"
        assert w_cue["cue_foreground"]["data"]["autoAdvance"] == "8"
        assert w_cue["cue_foreground"]["data"]["autoAdvanceComplete"] == "loop"

    assert updated_cues[3]["displayName"] == "Titel"
    assert updated_cues[3]["cue_name"] == "Titel"
    assert updated_cues[3]["cue_background"]["media"] == "new-title"
    assert "thumbnail" not in updated_cues[3]
    assert updated_cues[5]["displayName"] == "Titel"
    assert updated_cues[5]["cue_name"] == "Titel"
    assert updated_cues[5]["cue_background"]["media"] == "new-title"
    assert updated_cues[7]["displayName"] == "Predigt"
    assert updated_cues[7]["cue_name"] == "Predigt"
    assert updated_cues[7]["cue_background"]["media"] == "new-predigt"

    for s_cue in (updated_cues[4], updated_cues[6]):
        assert s_cue["cue_background"]["media"] == "new-clear"
        assert s_cue["cue_background"]["data"]["loop"] is True
        assert "thumbnail" not in s_cue


def test_apply_canva_assets_to_cuelist_inserts_missing_cues(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Alex"})

    raw_cues = [
        {"cue_id": "g-main", "cue_type": "g", "cue_name": "Main", "displayName": "Main"},
        {
            "cue_id": "song-1",
            "cue_name": "",
            "displayName": "Amazing Grace",
            "cue_foreground": {"type": "text", "text": "s-1"},
            "cue_background": {"type": ""},
        },
    ]
    doc = {
        "fields": {
            "name": {"stringValue": "4. Advent"},
            "data": {"mapValue": {"fields": {"cues": api._to_firestore_value(raw_cues)}}},
        }
    }
    captured = {}

    def fake_patch(url, headers=None, json=None):
        captured["json"] = json
        return _make_resp(200, {"ok": True})

    with patch("worshiptools_api.requests.get", return_value=_make_resp(200, doc)), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        summary = api.apply_canva_assets_to_cuelist(
            "svc-empty",
            {
                "werbung": {"id": "w-id", "name": "Werbung_Advent.pdf"},
                "title": {"id": "t-id", "name": "Title_Advent"},
                "predigt": {"id": "p-id", "name": "Predigt_Advent"},
                "clear": {"id": "c-id", "name": "Clear_Advent"},
            },
        )

    assert summary["main_group_created"] is False
    assert summary["werbung_groups_created"] == 2
    assert summary["werbung_inserted"] == 2
    assert summary["werbung_updated"] == 0
    assert summary["title_inserted"] == 1
    assert summary["predigt_inserted"] == 1
    assert summary["songs_background_updated"] == 1

    cues = api._from_firestore_value(captured["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    # [Werbung, w1, Main, Title, Song (Clear BG), Predigt, Werbung, w2]
    assert len(cues) == 8
    assert cues[0]["cue_type"] == "g" and cues[0]["displayName"] == "Werbung"
    assert cues[1]["displayName"] == "Werbung" and cues[1]["cue_name"] == "Werbung"
    assert cues[1]["cue_foreground"]["presentation"] == "w-id"
    assert cues[1]["cue_foreground"]["data"] == {"autoAdvance": "8", "autoAdvanceComplete": "loop"}
    assert cues[2]["cue_type"] == "g" and cues[2]["displayName"] == "Main"
    assert cues[3]["displayName"] == "Titel" and cues[3]["cue_name"] == "Titel"
    assert cues[4]["cue_background"]["media"] == "c-id"
    assert cues[5]["displayName"] == "Predigt" and cues[5]["cue_name"] == "Predigt"
    assert cues[6]["cue_type"] == "g" and cues[6]["displayName"] == "Werbung"
    assert cues[7]["displayName"] == "Werbung" and cues[7]["cue_name"] == "Werbung"
    assert cues[7]["cue_foreground"]["presentation"] == "w-id"
    assert cues[7]["cue_foreground"]["data"] == {"autoAdvance": "8", "autoAdvanceComplete": "loop"}


def test_apply_canva_assets_to_cuelist_creates_main_and_two_werbung_on_song_only_cuelist(monkeypatch):
    api = _make_wt_api(monkeypatch)
    api._request_root = MagicMock(return_value={"id": "u-1", "firstName": "Alex"})

    assets = {
        "werbung": {"id": "w-id", "name": "Werbung_Test.pdf"},
        "title": {"id": "t-id", "name": "Title_Test"},
        "predigt": {"id": "p-id", "name": "Predigt_Test"},
        "clear": {"id": "c-id", "name": "Clear_Test"},
    }

    # Case 1: Song-only cuelist with no groups at all
    song_only_doc = {
        "fields": {
            "name": {"stringValue": "Song Only"},
            "data": {
                "mapValue": {
                    "fields": {
                        "cues": api._to_firestore_value([
                            {
                                "cue_id": "song-1",
                                "cue_name": "",
                                "displayName": "Song 1",
                                "cue_foreground": {"type": "text", "text": "s-1"},
                                "cue_background": {"type": ""},
                            }
                        ])
                    }
                }
            },
        }
    }
    captured1 = {}
    with patch("worshiptools_api.requests.get", return_value=_make_resp(200, song_only_doc)), \
         patch("worshiptools_api.requests.patch", side_effect=lambda url, headers=None, json=None: (captured1.setdefault("json", json), _make_resp(200, {"ok": True}))[1]):
        res1 = api.apply_canva_assets_to_cuelist("svc-songs", assets)

    assert res1["main_group_created"] is True
    assert res1["werbung_groups_created"] == 2
    assert res1["werbung_inserted"] == 2
    cues1 = api._from_firestore_value(captured1["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    assert [(c.get("cue_type"), c["displayName"]) for c in cues1] == [
        ("g", "Werbung"),
        ("", "Werbung"),
        ("g", "Main"),
        ("", "Titel"),
        ("", "Song 1"),
        ("", "Predigt"),
        ("g", "Werbung"),
        ("", "Werbung"),
    ]
    assert cues1[4]["cue_background"]["media"] == "c-id"
    assert cues1[1]["cue_foreground"]["data"] == {"autoAdvance": "8", "autoAdvanceComplete": "loop"}
    assert cues1[7]["cue_foreground"]["data"] == {"autoAdvance": "8", "autoAdvanceComplete": "loop"}

    # Case 2: Leading Werbung + Main only -> updates w1 in-place and adds trailing Werbung + w2
    partial_doc = {
        "fields": {
            "name": {"stringValue": "One Werbung"},
            "data": {
                "mapValue": {
                    "fields": {
                        "cues": api._to_firestore_value([
                            {"cue_id": "g-w1", "cue_type": "g", "cue_name": "Werbung", "displayName": "Werbung"},
                            {
                                "cue_id": "w-old",
                                "cue_name": "",
                                "displayName": "Werbung_Old.pdf",
                                "cue_foreground": {"type": "slides", "presentation": "old-w", "data": {}},
                                "cue_background": {"type": ""},
                            },
                            {"cue_id": "g-main", "cue_type": "g", "cue_name": "Main", "displayName": "Main"},
                            {
                                "cue_id": "song-1",
                                "cue_name": "",
                                "displayName": "Song 1",
                                "cue_foreground": {"type": "text", "text": "s-1"},
                                "cue_background": {"type": ""},
                            },
                        ])
                    }
                }
            },
        }
    }
    captured2 = {}
    with patch("worshiptools_api.requests.get", return_value=_make_resp(200, partial_doc)), \
         patch("worshiptools_api.requests.patch", side_effect=lambda url, headers=None, json=None: (captured2.setdefault("json", json), _make_resp(200, {"ok": True}))[1]):
        res2 = api.apply_canva_assets_to_cuelist("svc-partial", assets)

    assert res2["main_group_created"] is False
    assert res2["werbung_groups_created"] == 1
    assert res2["werbung_updated"] == 1
    assert res2["werbung_inserted"] == 1
    cues2 = api._from_firestore_value(captured2["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    assert cues2[1]["cue_id"] == "w-old"
    assert cues2[1]["displayName"] == "Werbung" and cues2[1]["cue_name"] == "Werbung"
    assert cues2[1]["cue_foreground"]["presentation"] == "w-id"
    assert cues2[6]["cue_type"] == "g" and cues2[6]["displayName"] == "Werbung"
    assert cues2[7]["displayName"] == "Werbung" and cues2[7]["cue_name"] == "Werbung"
    assert cues2[7]["cue_foreground"]["presentation"] == "w-id"


def test_upload_urls_auto_applies_to_matched_cuelist(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "secret-key")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    main_mod = importlib.reload(sys.modules["main"]) if "main" in sys.modules else importlib.import_module("main")

    fake_resp = MagicMock()
    fake_resp.content = b"dummy-bytes"
    fake_resp.raise_for_status.return_value = None

    def fake_upload_img(name, image_bytes, media_id=None, overwrite=True):
        assert overwrite is True
        return {"id": f"id-{name}", "name": name, "overwritten": True}

    def fake_upload_pres(name, pptx_bytes, media_id=None, overwrite=True):
        assert overwrite is True
        return {"id": "id-werbung", "name": name, "slides": 3, "overwritten": False}

    apply_mock = MagicMock(return_value={"service_id": "svc-13", "werbung_updated": 2, "auto_advance_seconds": 8})
    default_bg_mock = MagicMock(return_value={"media_id": "id-Clear_13.12.2026", "updated": True})

    with patch("requests.get", return_value=fake_resp), \
         patch.object(main_mod.wt_api, "upload_media_image", side_effect=fake_upload_img), \
         patch.object(main_mod.wt_api, "upload_media_presentation", side_effect=fake_upload_pres), \
         patch.object(
             main_mod.wt_api,
             "list_upcoming_services",
             return_value=[
                 {
                     "id": "svc-13",
                     "name": "Freue dich Welt",
                     "type": "Gottesdienst",
                     "times": ["2026-12-13T10:00:00"],
                     "date_iso": "2026-12-13",
                     "date_de": "13.12.2026",
                     "label": "13.12.2026 · Gottesdienst – Freue dich Welt",
                 }
             ],
         ), \
         patch.object(main_mod.wt_api, "apply_canva_assets_to_cuelist", apply_mock), \
         patch.object(main_mod.wt_api, "set_default_service_background", default_bg_mock):
        client = main_mod.app.test_client()
        r = client.post(
            "/api/upload-urls",
            headers={"Authorization": "Bearer secret-key"},
            json={
                "title": "Freue dich Welt | Gottesdienst 13.12.2026",
                "files": [
                    {"name": "Title_13.12.2026.png", "url": "https://cdn.example/1.png"},
                    {"name": "Predigt_13.12.2026.png", "url": "https://cdn.example/2.png"},
                    {"name": "Clear_13.12.2026.png", "url": "https://cdn.example/3.png"},
                    {"name": "Werbung_13.12.2026.pdf", "url": "https://cdn.example/w.pdf"},
                ],
            },
        )

    assert r.status_code == 200
    body = r.get_json()
    assert body["success"] is True
    assert body["count"] == 4
    assert body["cuelist"]["service_id"] == "svc-13"
    assert body["default_background"] == {
        "media_id": "id-Clear_13.12.2026",
        "name": "Clear_13.12.2026",
        "updated": True,
    }
    apply_mock.assert_called_once()
    default_bg_mock.assert_called_once_with("id-Clear_13.12.2026")
    kwargs = apply_mock.call_args.kwargs
    assert kwargs["service_id"] == "svc-13"
    assert kwargs["auto_advance_seconds"] == 8
    assert kwargs["auto_advance_loop"] is True
    assert kwargs["set_song_background"] is True
    assert set(kwargs["assets"].keys()) == {"title", "predigt", "clear", "werbung"}


def test_set_default_service_background_patches_account_doc(monkeypatch):
    api = _make_wt_api(monkeypatch)
    calls = []

    def fake_patch(url, headers=None, params=None, json=None):
        calls.append((url, dict(headers or {}), params, json))
        if len(calls) == 1:
            return _make_resp(401)
        return _make_resp(200, {"name": url})

    with patch.object(api, "get_firebase_id_token", side_effect=["tok-1", "tok-2"]) as mock_tok, \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        res = api.set_default_service_background("clear-media-1")

    assert res == {"media_id": "clear-media-1", "updated": True}
    assert mock_tok.call_count == 2
    assert calls[0][0].endswith("/accounts/acc-123")
    assert calls[0][1]["Authorization"] == "Bearer tok-1"
    assert calls[1][1]["Authorization"] == "Bearer tok-2"
    assert calls[1][2] == {"updateMask.fieldPaths": "defaultCueBackground"}
    assert calls[1][3] == {"fields": {"defaultCueBackground": {"stringValue": "clear-media-1"}}}


def test_portal_routes_html_auth_and_endpoints(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "api-key-1")
    monkeypatch.setenv("PORTAL_ACCESS_CODE", "team-secret")
    monkeypatch.setenv("N8N_WEBHOOK_BASE_URL", "https://n8n.example/webhook")
    monkeypatch.setenv("PORTAL_N8N_SECRET", "n8n-shared")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    main_mod = importlib.reload(sys.modules["main"]) if "main" in sys.modules else importlib.import_module("main")
    client = main_mod.app.test_client()

    # HTML pages are reachable
    for path in ("/canva", "/portal", "/canva/privacy", "/canva/terms"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "text/html" in resp.content_type

    # Portal API enforces PORTAL_ACCESS_CODE
    assert client.get("/api/portal/services").status_code == 401
    with patch.object(main_mod.wt_api, "list_upcoming_services", return_value=[{"id": "s1", "label": "S1"}]):
        ok_svc = client.get("/api/portal/services", headers={"X-Portal-Code": "team-secret"})
        assert ok_svc.status_code == 200
        assert ok_svc.get_json()["services"] == [{"id": "s1", "label": "S1"}]

    # /api/portal/publish extracts designId from Canva URL and sends X-Portal-Secret
    post_mock = MagicMock(return_value=_make_resp(200, {"ok": True, "count": 4}))
    with patch("requests.post", post_mock):
        pub_r = client.post(
            "/api/portal/publish",
            headers={"X-Portal-Code": "team-secret"},
            json={
                "designId": "https://www.canva.com/design/DAGabc12345/edit",
                "title": "Test 13.12.2026",
                "auto_advance_seconds": 8,
            },
        )
    assert pub_r.status_code == 200
    assert pub_r.get_json()["ok"] is True
    assert post_mock.call_args.args[0] == "https://n8n.example/webhook/canva-download"
    assert post_mock.call_args.kwargs["headers"]["X-Portal-Secret"] == "n8n-shared"
    assert post_mock.call_args.kwargs["json"]["designId"] == "DAGabc12345"

    # /api/worshiptools/cuelists and /api/storage/stats enforce SYNC_API_KEY
    assert client.get("/api/worshiptools/cuelists").status_code == 401
    with patch.object(main_mod.wt_api, "list_upcoming_services", return_value=[{"id": "s1"}]):
        cl_r = client.get("/api/worshiptools/cuelists", headers={"Authorization": "Bearer api-key-1"})
        assert cl_r.status_code == 200
        assert cl_r.get_json()["count"] == 1

    with patch.object(main_mod.wt_api, "get_storage_stats", return_value={"used_bytes": 500, "quota_bytes": 1000}):
        st_r = client.get("/api/storage/stats", headers={"Authorization": "Bearer api-key-1"})
        assert st_r.status_code == 200
        assert st_r.get_json()["percent_used"] == 50.0


def test_firestore_listener_force_refreshes_near_expiry_token(monkeypatch):
    api = _make_wt_api(monkeypatch)
    listener = FirestoreSyncListener(api, on_change=lambda info: None, debounce_seconds=0.05)

    calls = []

    def fake_get_token(force_refresh=False):
        calls.append(force_refresh)
        if len(calls) == 1:
            return "near-expiry-jwt"
        listener._stop_event.set()
        return "fresh-jwt"

    def fake_is_expired(tok, leeway_seconds=60):
        # First token is near expiry at leeway=300; second stops immediately
        return tok == "near-expiry-jwt" and leeway_seconds >= 300

    api.get_firebase_id_token = MagicMock(side_effect=fake_get_token)
    api._is_jwt_expired = MagicMock(side_effect=fake_is_expired)
    listener._open_channel = MagicMock(return_value=("sid-1", "gs-1"))
    listener._stop_event.wait = MagicMock(return_value=False)

    listener._run_loop()

    assert calls == [False, True]
    assert listener._open_channel.call_count == 2
    assert listener._stop_event.wait.called
    # Rapid reconnect must back off (>= 2.0s), not loop every 1.0s
    assert listener._stop_event.wait.call_args.kwargs["timeout"] >= 2.0


def test_append_assets_to_cuelist_groups_and_auto_advance(monkeypatch):
    api = _make_wt_api(monkeypatch)
    initial_cues = [
        {"cue_id": "g-main", "cue_type": "g", "cue_name": "Main", "displayName": "Main"},
        {"cue_id": "c-song", "cue_name": "", "displayName": "Song 1", "cue_foreground": {"type": "text"}, "cue_background": {"type": ""}},
        {"cue_id": "g-end", "cue_type": "g", "cue_name": "Closing", "displayName": "Closing"},
    ]

    def _make_doc(cues_list):
        return {
            "fields": {
                "name": {"stringValue": "Sunday Service"},
                "data": {"mapValue": {"fields": {"cues": api._to_firestore_value(cues_list)}}},
            }
        }

    saved_docs = []

    def fake_get(url, headers=None):
        return _make_resp(200, _make_doc(saved_docs[-1] if saved_docs else initial_cues))

    def fake_patch(url, headers=None, json=None):
        cues_val = api._from_firestore_value(json["fields"]["data"]["mapValue"]["fields"]["cues"])
        saved_docs.append(cues_val)
        return _make_resp(200, json)

    with patch.object(api, "get_firebase_id_token", return_value="tok"), \
         patch.object(api, "get_write_metadata", return_value={"user": "u1", "client": "c1"}), \
         patch("worshiptools_api.requests.get", side_effect=fake_get), \
         patch("worshiptools_api.requests.patch", side_effect=fake_patch):
        # 1. Insert into existing group (case-insensitive)
        r1 = api.append_assets_to_cuelist(
            service_id="svc-1",
            items=[
                {"id": "img-1", "type": "media", "name": "Slide 01"},
                {"id": "pdf-1", "type": "presentation", "name": "Ads.pdf"},
            ],
            group_name="main",
            auto_advance_seconds=6,
            auto_advance_loop=True,
        )
        assert r1["mode"] == "append"
        assert r1["group_created"] is False
        assert r1["items_inserted"] == 2
        cues1 = saved_docs[-1]
        assert [c["displayName"] for c in cues1] == ["Main", "Song 1", "Slide 01", "Ads.pdf", "Closing"]
        assert cues1[2]["cue_background"]["media"] == "img-1"
        assert cues1[3]["cue_foreground"]["presentation"] == "pdf-1"
        assert cues1[3]["cue_foreground"]["data"] == {"autoAdvance": "6", "autoAdvanceComplete": "loop"}

        # 2. Insert into new group
        r2 = api.append_assets_to_cuelist(
            service_id="svc-1",
            items=[{"id": "img-2", "type": "media", "name": "Slide 02"}],
            group_name="Medien",
        )
        assert r2["group_created"] is True
        cues2 = saved_docs[-1]
        assert cues2[-2]["cue_type"] == "g"
        assert cues2[-2]["displayName"] == "Medien"
        assert cues2[-1]["displayName"] == "Slide 02"

        # 3. Append with no group
        r3 = api.append_assets_to_cuelist(
            service_id="svc-1",
            items=[{"id": "img-3", "type": "media", "name": "Slide 03"}],
            group_name=None,
        )
        assert r3["group_name"] is None
        assert r3["group_created"] is False
        assert saved_docs[-1][-1]["displayName"] == "Slide 03"


def test_upload_urls_cuelist_modes_and_per_file_default_bg(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("SYNC_API_KEY", "api-key-1")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")

    main_mod = importlib.reload(sys.modules["main"]) if "main" in sys.modules else importlib.import_module("main")
    client = main_mod.app.test_client()
    hdr = {"Authorization": "Bearer api-key-1"}

    def fake_upload_img(name, image_bytes, overwrite=True):
        return {"id": f"id-{name}", "name": name, "overwritten": False}

    def fake_upload_pres(name, pptx_bytes, overwrite=True):
        return {"id": f"id-{name}", "name": name, "overwritten": False}

    with patch("requests.get", return_value=SimpleNamespace(content=b"bytes", raise_for_status=lambda: None)), \
         patch.object(main_mod.wt_api, "upload_media_image", side_effect=fake_upload_img), \
         patch.object(main_mod.wt_api, "upload_media_presentation", side_effect=fake_upload_pres), \
         patch.object(main_mod.wt_api, "find_service_by_title_or_date", return_value={"id": "svc-99"}) as match_mock, \
         patch.object(main_mod.wt_api, "apply_canva_assets_to_cuelist") as smart_mock, \
         patch.object(main_mod.wt_api, "append_assets_to_cuelist", return_value={"service_id": "svc-99", "mode": "append", "items_inserted": 2}) as append_mock, \
         patch.object(main_mod.wt_api, "set_default_service_background", return_value={"media_id": "id-MyBg", "updated": True}) as bg_mock:

        # cuelist_mode = "none" skips cuelist updates cleanly
        r_none = client.post(
            "/api/upload-urls",
            headers=hdr,
            json={
                "title": "Generic 13.12.2026",
                "cuelist_mode": "none",
                "files": [{"name": "Title_Test.png", "url": "https://cdn.example/t.png"}],
            },
        )
        assert r_none.status_code == 200
        assert r_none.get_json()["cuelist"] is None
        smart_mock.assert_not_called()
        append_mock.assert_not_called()
        match_mock.assert_not_called()

        # cuelist_mode = "append" + per-file set_as_default_background
        r_app = client.post(
            "/api/upload-urls",
            headers=hdr,
            json={
                "title": "Generic 13.12.2026",
                "cuelist_mode": "append",
                "cuelist_group": "Medien",
                "service_id": "svc-99",
                "auto_advance_seconds": 5,
                "auto_advance_loop": False,
                "set_default_background": False,
                "files": [
                    {"name": "MyBg.png", "url": "https://cdn.example/bg.png", "set_as_default_background": True},
                    {"name": "Deck.pdf", "url": "https://cdn.example/d.pdf"},
                ],
            },
        )
        assert r_app.status_code == 200
        body = r_app.get_json()
        assert body["cuelist"]["mode"] == "append"
        assert body["default_background"] == {"media_id": "id-MyBg", "name": "MyBg", "updated": True}
        smart_mock.assert_not_called()
        append_mock.assert_called_once()
        akw = append_mock.call_args.kwargs
        assert akw["service_id"] == "svc-99"
        assert akw["group_name"] == "Medien"
        assert akw["auto_advance_seconds"] == 5
        assert akw["auto_advance_loop"] is False
        assert len(akw["items"]) == 2
        bg_mock.assert_called_once_with("id-MyBg")


def test_group_headers_and_cues_include_presenter_required_fields_and_repair_legacy(monkeypatch):
    api = _make_wt_api(monkeypatch)
    legacy_group = {"cue_id": "old-g", "cue_type": "g", "cue_name": "Main", "displayName": "Main"}
    legacy_doc = {
        "fields": {
            "name": {"stringValue": "Legacy Service"},
            "data": {"mapValue": {"fields": {"cues": api._to_firestore_value([legacy_group])}}},
        }
    }
    captured_apply = {}

    with patch.object(api, "get_firebase_id_token", return_value="tok"), \
         patch.object(api, "get_write_metadata", return_value={"user": "u1", "client": "c1"}), \
         patch("worshiptools_api.requests.get", return_value=_make_resp(200, legacy_doc)), \
         patch(
             "worshiptools_api.requests.patch",
             side_effect=lambda url, headers=None, json=None: (
                 captured_apply.setdefault("json", json),
                 _make_resp(200, {"ok": True}),
             )[1],
         ):
        api.apply_canva_assets_to_cuelist(
            service_id="svc-legacy",
            assets={
                "werbung": {"id": "w-1", "name": "Werbung.pdf"},
                "title": {"id": "t-1", "name": "Title.png"},
                "predigt": {"id": "p-1", "name": "Predigt.png"},
            },
        )

    cues_apply = api._from_firestore_value(captured_apply["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    assert len(cues_apply) == 7

    for cue in cues_apply:
        assert cue["apps"] == []
        assert cue["cue_options"] == {}
        assert isinstance(cue["cue_foreground"], dict) and "type" in cue["cue_foreground"]
        assert isinstance(cue["cue_background"], dict) and "type" in cue["cue_background"]
        assert isinstance(cue["cue_background"]["data"], dict)

    groups_apply = [c for c in cues_apply if c.get("cue_type") == "g"]
    assert len(groups_apply) == 3  # leading Werbung, repaired Main, trailing Werbung
    for g in groups_apply:
        assert g["cue_type"] == "g"
        assert g["cue_name"]
        assert g["displayName"]
        assert g["cue_id"]
        assert g["cue_foreground"] == {"type": ""}
        assert g["cue_background"] == {"type": "", "data": {"inherit": False}}

    non_groups_apply = [c for c in cues_apply if c.get("cue_type") != "g"]
    assert all(c["cue_type"] == "" for c in non_groups_apply)

    # Also verify append_assets_to_cuelist repairs legacy headers and emits full fields
    legacy_doc2 = {
        "fields": {
            "name": {"stringValue": "Legacy Service 2"},
            "data": {"mapValue": {"fields": {"cues": api._to_firestore_value([dict(legacy_group)])}}},
        }
    }
    captured_append = {}
    with patch.object(api, "get_firebase_id_token", return_value="tok"), \
         patch.object(api, "get_write_metadata", return_value={"user": "u1", "client": "c1"}), \
         patch("worshiptools_api.requests.get", return_value=_make_resp(200, legacy_doc2)), \
         patch(
             "worshiptools_api.requests.patch",
             side_effect=lambda url, headers=None, json=None: (
                 captured_append.setdefault("json", json),
                 _make_resp(200, {"ok": True}),
             )[1],
         ):
        api.append_assets_to_cuelist(
            service_id="svc-legacy-2",
            items=[
                {"id": "pres-1", "type": "presentation", "name": "Slides.pdf"},
                {"id": "img-1", "type": "media", "name": "Banner.png"},
            ],
            group_name="Medien",
            auto_advance_seconds=5,
            auto_advance_loop=True,
        )

    cues_append = api._from_firestore_value(captured_append["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    assert len(cues_append) == 4  # repaired Main, new Medien, Slides.pdf, Banner.png
    for cue in cues_append:
        assert cue["apps"] == []
        assert cue["cue_options"] == {}
        assert isinstance(cue["cue_foreground"], dict) and "type" in cue["cue_foreground"]
        assert isinstance(cue["cue_background"], dict) and "type" in cue["cue_background"]
        assert isinstance(cue["cue_background"]["data"], dict)

    assert cues_append[0]["cue_id"] == "old-g"
    assert cues_append[0]["cue_foreground"] == {"type": ""}
    assert cues_append[0]["cue_background"] == {"type": "", "data": {"inherit": False}}
    assert cues_append[1]["cue_type"] == "g" and cues_append[1]["displayName"] == "Medien"
    assert cues_append[1]["cue_foreground"] == {"type": ""}
    assert cues_append[1]["cue_background"] == {"type": "", "data": {"inherit": False}}
    assert cues_append[2]["cue_type"] == ""
    assert cues_append[3]["cue_type"] == ""


def test_apply_canva_assets_preserves_custom_clean_titles_and_shortens_filenames(monkeypatch):
    api = _make_wt_api(monkeypatch)
    raw_cues = [
        {
            "cue_id": "p-custom",
            "cue_type": "",
            "cue_name": "Predigt: Hoffnung",
            "displayName": "Predigt: Hoffnung",
            "cue_foreground": {"type": ""},
            "cue_background": {"type": "media", "media": "old-p1", "data": {}},
        },
        {
            "cue_id": "p-file",
            "cue_type": "",
            "cue_name": "",
            "displayName": "Predigt_Test 20.12.2026",
            "cue_foreground": {"type": ""},
            "cue_background": {"type": "media", "media": "old-p2", "data": {}},
        },
    ]
    doc = {
        "fields": {
            "name": {"stringValue": "Test Service"},
            "data": {"mapValue": {"fields": {"cues": api._to_firestore_value(raw_cues)}}},
        }
    }
    captured = {}
    with patch.object(api, "get_firebase_id_token", return_value="tok"), \
         patch.object(api, "get_write_metadata", return_value={"user": "u1", "client": "c1"}), \
         patch("worshiptools_api.requests.get", return_value=_make_resp(200, doc)), \
         patch(
             "worshiptools_api.requests.patch",
             side_effect=lambda url, headers=None, json=None: (
                 captured.setdefault("json", json),
                 _make_resp(200, {"ok": True}),
             )[1],
         ):
        api.apply_canva_assets_to_cuelist(
            service_id="svc-titles",
            assets={"predigt": {"id": "new-p", "name": "Predigt_Test 20.12.2026"}},
        )

    cues = api._from_firestore_value(captured["json"]["fields"]["data"]["mapValue"]["fields"]["cues"])
    predigt_cues = [c for c in cues if c.get("cue_type") != "g"]
    assert predigt_cues[0]["displayName"] == "Predigt: Hoffnung"
    assert predigt_cues[0]["cue_name"] == "Predigt: Hoffnung"
    assert predigt_cues[1]["displayName"] == "Predigt"
    assert predigt_cues[1]["cue_name"] == "Predigt"
