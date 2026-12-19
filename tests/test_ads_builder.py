import importlib
import io
import json
import os
import sys
import tempfile
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageDraw

from ads_builder import (
    AdsSlideBuilder,
    SLIDE_HEIGHT,
    SLIDE_WIDTH,
    analyze_background_theme,
    create_default_background,
    merge_ads_config,
    prepare_background,
    render_detail_slide,
    render_overlay_slide,
    render_overview_slides,
)
from ct_client import ChurchToolsClient
from worshiptools_api import Worshiptools_API


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_solid_bg(color, size=(1920, 1080)) -> bytes:
    return _png_bytes(Image.new("RGB", size, color))


def _make_poster_bytes(size=(1000, 1000)) -> bytes:
    img = Image.new("RGB", size, (34, 90, 140))
    d = ImageDraw.Draw(img)
    d.rectangle((20, 20, size[0] - 20, size[1] - 20), outline=(255, 220, 100), width=18)
    d.ellipse((240, 240, 760, 760), fill=(255, 220, 100))
    return _png_bytes(img)


def _make_transparent_overlay(color=(255, 255, 255, 235), size=(1920, 1080)) -> bytes:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((700, 360, 1220, 720), radius=40, fill=color)
    return _png_bytes(img)


# ---------------------------------------------------------------------------
# ChurchToolsClient appointments tests
# ---------------------------------------------------------------------------


def test_ct_get_appointments_v3_and_flat_with_filters():
    client = ChurchToolsClient("https://example.church.tools", "secret-token")

    calendars = [
        {"id": 1, "name": "Gottesdienst", "isPublic": True, "isPrivate": False, "iCalSourceUrl": None},
        {"id": 2, "name": "Jugend", "isPublic": True, "isPrivate": False, "iCalSourceUrl": ""},
        {"id": 3, "name": "Feiertage", "isPublic": True, "isPrivate": False, "iCalSourceUrl": "https://example.org/cal.ics"},
        {"id": 4, "name": "Intern", "isPublic": False, "isPrivate": True, "iCalSourceUrl": None},
    ]
    raw_appts = [
        {
            "base": {
                "id": 10,
                "title": "Abendgottesdienst",
                "subtitle": "Mit Musik",
                "description": "Herzliche Einladung!",
                "allDay": False,
                "isInternal": False,
                "address": {
                    "name": "Gemeindehaus",
                    "street": "Musterstraße 1",
                    "zip": "12345",
                    "city": "Musterstadt",
                },
                "image": {
                    "fileUrl": "https://example.church.tools/?q=public/filedownload&id=10&filename=full",
                    "imageUrl": "https://example.church.tools/images/10/abc",
                    "imageOption": {"focus": {"x": 0.25, "y": 0.75}},
                },
                "link": "https://example.org/event",
                "calendar": {"id": 1, "name": "Gottesdienst", "color": "#38bdf8"},
            },
            "calculated": {"startDate": "2026-12-20T17:00:00Z", "endDate": "2026-12-20T18:30:00Z"},
        },
        {
            "id": 11,
            "caption": "Jugendabend",
            "note": "Pizza & Spiele",
            "information": "",
            "startDate": "2026-12-22",
            "endDate": "2026-12-22",
            "isInternal": False,
            "address": "Jugendraum",
            "image": "/images/11/flyer.png",
            "calendar": {"id": 2, "nameTranslated": "Jugend", "color": "green"},
        },
        {
            "base": {
                "id": 12,
                "title": "Leitungsteam intern",
                "isInternal": True,
                "calendar": {"id": 1, "name": "Gottesdienst"},
            },
            "calculated": {"startDate": "2026-12-21T18:00:00Z", "endDate": "2026-12-21T19:00:00Z"},
        },
    ]

    seen_calls = []

    def fake_request(method, endpoint, **kwargs):
        seen_calls.append((method, endpoint, kwargs))
        if endpoint == "calendars":
            return calendars
        if endpoint == "calendars/appointments":
            return raw_appts
        return []

    client.request = fake_request

    appts = client.get_appointments(from_date="2026-12-20", to_date="2027-01-10")
    assert len(appts) == 2

    # Confirm iCal & private calendars were excluded
    appt_call = [c for c in seen_calls if c[1] == "calendars/appointments"][0]
    cal_params = [v for k, v in appt_call[2]["params"] if k == "calendar_ids[]"]
    assert cal_params == [1, 2]

    first = appts[0]
    assert first["title"] == "Abendgottesdienst"
    assert first["location_name"] == "Gemeindehaus"
    assert first["location_address"] == "Musterstraße 1, 12345 Musterstadt"
    assert first["image_url"] == "https://example.church.tools/?q=public/filedownload&id=10&filename=full"
    assert first["image_focus"] == (0.25, 0.75)
    assert first["link"] == "https://example.org/event"

    second = appts[1]
    assert second["title"] == "Jugendabend"
    assert second["all_day"] is True
    assert second["image_url"] == "https://example.church.tools/images/11/flyer.png"
    assert second["location"] == "Jugendraum"


def test_ct_resolve_calendar_ids_and_safe_download_image():
    client = ChurchToolsClient("https://example.church.tools", "secret-token")
    client.request = lambda method, endpoint, **kwargs: [
        {"id": 2, "name": "Gottesdienst", "nameTranslated": "Gottesdienst"},
        {"id": 3, "name": "Jugend", "nameTranslated": "Youth"},
    ]
    assert client.resolve_calendar_ids(["gottesdienst", "3", 2, "youth"]) == [2, 3]

    session_resp = MagicMock(content=b"ct-img")
    session_resp.raise_for_status = MagicMock()
    ext_resp = MagicMock(content=b"ext-img")
    ext_resp.raise_for_status = MagicMock()

    with patch.object(client.session, "get", return_value=session_resp) as mock_sess, \
         patch("ct_client.requests.get", return_value=ext_resp) as mock_ext:
        assert client.download_image("/images/1/a.png") == b"ct-img"
        assert client.download_image("https://cdn.example.org/flyer.png") == b"ext-img"
        mock_sess.assert_called_once_with("https://example.church.tools/images/1/a.png", timeout=20)
        mock_ext.assert_called_once_with("https://cdn.example.org/flyer.png", timeout=20)


# ---------------------------------------------------------------------------
# AdsSlideBuilder filtering & rendering tests
# ---------------------------------------------------------------------------


def test_ads_builder_filtering_and_timezone_conversion():
    builder = AdsSlideBuilder()
    mock_ct = MagicMock()
    mock_ct.resolve_calendar_ids.return_value = [1, 2]
    mock_ct.get_appointments.return_value = [
        # Morning service on reference_date -> excluded when exclude_current_service=True
        {
            "title": "Gottesdienst",
            "subtitle": "Sonntag",
            "description": "",
            "start_raw": "2026-12-20T09:00:00Z",  # 10:00 Berlin
            "end_raw": "2026-12-20T10:30:00Z",
            "all_day": False,
            "calendar_id": 1,
            "calendar_name": "Gottesdienst",
        },
        # Duplicate morning service (same title & date)
        {
            "title": "Weihnachtsfeier",
            "subtitle": "Mit Chor",
            "description": "Beschreibung",
            "start_raw": "2026-12-20T17:00:00Z",  # 18:00 Berlin (evening -> kept!)
            "end_raw": "2026-12-20T19:00:00Z",
            "all_day": False,
            "calendar_id": 1,
            "calendar_name": "Gottesdienst",
        },
        {
            "title": "Weihnachtsfeier",
            "subtitle": "Duplikat",
            "description": "",
            "start_raw": "2026-12-20T17:00:00Z",
            "end_raw": "2026-12-20T19:00:00Z",
            "all_day": False,
            "calendar_id": 1,
            "calendar_name": "Gottesdienst",
        },
        {
            "title": "Probe",
            "subtitle": "",
            "description": "",
            "start_raw": "2026-12-22T18:00:00Z",
            "end_raw": "2026-12-22T20:00:00Z",
            "all_day": False,
            "calendar_id": 2,
            "calendar_name": "Jugend",
        },
    ]

    cfg = merge_ads_config({"ads_builder": {"exclude_titles": ["probe"], "days_ahead": 14}})
    events, meta = builder.fetch_events(mock_ct, cfg, reference_date=date(2026, 12, 20))
    assert len(events) == 1
    assert events[0]["title"] == "Weihnachtsfeier"
    assert events[0]["time_label"] == "18:00 Uhr"  # UTC+1 in December
    assert meta["from_date"] == "2026-12-20"
    assert meta["to_date"] == "2027-01-03"


def test_render_overview_detail_and_overlay_preserves_bg():
    dark_bg = prepare_background(_make_solid_bg((20, 30, 50)))
    light_bg = prepare_background(_make_solid_bg((240, 242, 248)))
    dark_theme = analyze_background_theme(dark_bg)
    light_theme = analyze_background_theme(light_bg)
    assert dark_theme["name"] == "dark"
    assert light_theme["name"] == "light"

    sample_events = [
        {
            "title": f"Gemeindetreff {i}",
            "subtitle": "Alle sind willkommen",
            "description": "Kurze Beschreibung für den Termin mit Getränken und Gesprächen.",
            "start_raw": f"2026-12-{20 + i:02d}T17:00:00Z",
            "end_raw": f"2026-12-{20 + i:02d}T19:00:00Z",
            "all_day": False,
            "calendar_name": "Gemeinde",
            "calendar_color": "#38bdf8",
            "location": "Gemeindehaus",
            "location_name": "Gemeindehaus",
            "location_address": "Musterstraße 1, Musterstadt",
            "image_url": "https://cdn.example.org/p.png" if i == 1 else None,
            "link": "https://example.org/info",
        }
        for i in range(1, 7)
    ]
    cfg = merge_ads_config({"ads_builder": {"overview_max_per_slide": 5}})
    ov_slides = render_overview_slides(dark_bg, dark_theme, sample_events, cfg, window_label="20.12. – 10.01.")
    assert len(ov_slides) == 2
    assert ov_slides[0][1:] == (SLIDE_WIDTH, SLIDE_HEIGHT)

    # Light overview also renders cleanly
    ov_light = render_overview_slides(light_bg, light_theme, sample_events[:2], cfg)
    assert len(ov_light) == 1

    # Detail slide with 1:1 flyer poster + QR code
    detail_img = render_detail_slide(dark_bg, dark_theme, sample_events[0], cfg, event_image_bytes=_make_poster_bytes())
    assert detail_img[1:] == (SLIDE_WIDTH, SLIDE_HEIGHT)

    # Detail slide without image + QR code
    detail_text = render_detail_slide(light_bg, light_theme, sample_events[1], cfg, event_image_bytes=None)
    assert detail_text[1:] == (SLIDE_WIDTH, SLIDE_HEIGHT)

    # Transparent overlay composited onto colored Sunday background preserves edge pixels
    sunday_color = (22, 118, 92)
    sunday_bg = prepare_background(_make_solid_bg(sunday_color))
    ov_jpg, w, h = render_overlay_slide(sunday_bg, _make_transparent_overlay((250, 250, 250, 255)))
    assert (w, h) == (SLIDE_WIDTH, SLIDE_HEIGHT)
    with Image.open(io.BytesIO(ov_jpg)) as out:
        corner = out.getpixel((30, 30))
        center = out.getpixel((960, 540))
        assert all(abs(corner[i] - sunday_color[i]) <= 5 for i in range(3))
        assert all(c > 240 for c in center)


def test_clear_corner_retouch_and_custom_slide_order():
    # Bright solid green background with a pure red box in bottom-right corner
    img = Image.new("RGB", (1920, 1080), (40, 120, 80))
    d = ImageDraw.Draw(img)
    d.rectangle((1650, 880, 1900, 1060), fill=(255, 0, 0))
    raw_bytes = _png_bytes(img)

    cleaned = prepare_background(
        raw_bytes,
        is_clear_fallback=True,
        clear_corner_retouch=True,
        logo_mask_box=[0.84, 0.80, 1.0, 1.0],
    )
    r, g, b = cleaned.getpixel((1780, 960))
    assert g > r and abs(g - 120) < 20 and r < 70

    builder = AdsSlideBuilder()
    canva_jpg = _png_bytes(create_default_background("dark"))
    result = builder.build_deck(
        events=[{
            "title": "Testevent",
            "subtitle": "",
            "description": "Beschreibung",
            "start_raw": "2026-12-24T16:00:00Z",
            "end_raw": "2026-12-24T17:00:00Z",
            "all_day": False,
            "calendar_name": "Gottesdienst",
        }],
        background_bytes=raw_bytes,
        canva_slides=[(canva_jpg, 1920, 1080)],
        overlay_images=[("insta.png", _make_transparent_overlay())],
        config={"slide_order": ["overlays", "ct_overview", "canva", "ct_details"]},
    )
    assert result.labels[0] == "Overlay: insta"
    assert result.labels[1] == "Übersicht"
    assert result.labels[2] == "Canva Folie 1"
    assert result.labels[3] == "Event: Testevent"
    assert result.stats["total_slides"] == 4
    assert result.stats["background_blur_radius"] == 24.0


def test_background_blur_smooths_textured_background():
    # High-contrast checkerboard pattern should smooth into midtones when blurred
    textured = Image.new("RGB", (1920, 1080), (20, 40, 30))
    td = ImageDraw.Draw(textured)
    for x in range(0, 1920, 40):
        for y in range(0, 1080, 40):
            if ((x // 40) + (y // 40)) % 2 == 0:
                td.rectangle((x, y, x + 39, y + 39), fill=(220, 240, 230))
    raw_bytes = _png_bytes(textured)

    sharp_bg = prepare_background(raw_bytes, blur_radius=0)
    blurred_bg = prepare_background(raw_bytes, blur_radius=24)

    # Interior checker cell (420,420) drops from bright ~220 toward midtone ~120 when blurred
    assert sharp_bg.getpixel((420, 420))[0] > 200
    assert 95 <= blurred_bg.getpixel((420, 420))[0] <= 155


# ---------------------------------------------------------------------------
# Worshiptools_API.upload_media_presentation_images tests
# ---------------------------------------------------------------------------


def test_upload_media_presentation_images_uploads_and_patches(monkeypatch):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-wt-token")
    api = Worshiptools_API("test@example.org", "pw", "acc-123")
    api.find_library_item_by_name = MagicMock(return_value="existing-pres-id")
    api._check_storage_quota = MagicMock()
    api._upload_to_firebase_storage = MagicMock()
    api.get_firebase_id_token = MagicMock(return_value="fb-tok")
    api.get_write_metadata = MagicMock(return_value={"client": {"name": "api"}, "user": {"id": "u1"}})

    jpg_bytes = io.BytesIO()
    Image.new("RGB", (1920, 1080), (10, 20, 30)).save(jpg_bytes, format="JPEG")
    slide_data = jpg_bytes.getvalue()

    mock_resp = MagicMock(status_code=200)
    mock_resp.raise_for_status = MagicMock()
    with patch("worshiptools_api.requests.patch", return_value=mock_resp) as mock_patch:
        info = api.upload_media_presentation_images(
            name="Werbung_Test.pdf",
            slide_images=[(slide_data, 1920, 1080), (slide_data, 1920, 1080)],
            overwrite=True,
            is_pdf=True,
        )

    assert info["id"] == "existing-pres-id"
    assert info["slides"] == 2
    assert info["overwritten"] is True
    assert api._upload_to_firebase_storage.call_count == 4  # 2 slides + 2 thumbs
    patch_body = mock_patch.call_args.kwargs["json"]
    assert patch_body["fields"]["data"]["mapValue"]["fields"]["external"]["mapValue"]["fields"]["source"]["stringValue"] == "pdf"


# ---------------------------------------------------------------------------
# Flask route tests
# ---------------------------------------------------------------------------


def _sample_ct_events():
    return [
        {
            "id": 101,
            "title": "Abendmusik",
            "subtitle": "Mit Band",
            "description": "Eintritt frei, komm vorbei!",
            "start_raw": "2026-12-27T17:00:00Z",
            "end_raw": "2026-12-27T19:00:00Z",
            "all_day": False,
            "is_internal": False,
            "calendar_id": 1,
            "calendar_name": "Gottesdienst",
            "calendar_color": "#38bdf8",
            "location_name": "Gemeindehaus",
            "location_address": "Hauptstraße 1",
            "location": "Gemeindehaus",
            "image_url": None,
            "image_focus": (0.5, 0.5),
            "link": "https://example.org/abendmusik",
        }
    ]


def _load_main_for_test(monkeypatch, tmp_path):
    monkeypatch.setenv("WORSHIPTOOLS_TOKEN", "test-wt-token")
    monkeypatch.setenv("WORSHIPTOOLS_ACCOUNT_ID", "acc-test")
    monkeypatch.setenv("CT_URL", "https://example.church.tools")
    monkeypatch.setenv("CT_TOKEN", "ct-test")
    monkeypatch.setenv("SYNC_API_KEY", "")
    monkeypatch.setenv("PORTAL_ACCESS_CODE", "")
    monkeypatch.setenv("SYNC_STATE_DB", str(tmp_path / "sync_state.sqlite"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "nonexistent_config.yaml"))
    if "main" in sys.modules:
        return importlib.reload(sys.modules["main"])
    return importlib.import_module("main")


def test_flask_ads_endpoints_and_overlays_crud(tmp_path, monkeypatch):
    app_main = _load_main_for_test(monkeypatch, tmp_path)
    client = app_main.app.test_client()
    state_file = tmp_path / "sync_state.sqlite"
    bg_bytes = _make_solid_bg((18, 35, 65))
    overlay_bytes = _make_transparent_overlay()

    with patch.object(app_main, "API_KEY", ""), \
         patch.object(app_main, "PORTAL_ACCESS_CODE", ""), \
         patch.object(app_main, "STATE_DB", str(state_file)), \
         patch.object(app_main.ct_client, "get_appointments", return_value=_sample_ct_events()), \
         patch.object(app_main.wt_api, "upload_media_presentation_images", return_value={"id": "pres-1", "name": "Werbung_Test.pdf", "slides": 3}), \
         patch.object(app_main.wt_api, "find_service_by_title_or_date", return_value={"id": "srv-1"}), \
         patch.object(app_main.wt_api, "apply_canva_assets_to_cuelist", return_value={"matched": True, "updated": True}):

        # Upload local overlay PNG
        r_up = client.post(
            "/api/ads/overlays",
            data={"file": (io.BytesIO(overlay_bytes), "instagram.png")},
            content_type="multipart/form-data",
        )
        assert r_up.status_code == 201
        assert r_up.get_json()["name"] == "instagram.png"

        # Reject non-PNG
        r_bad = client.post(
            "/api/ads/overlays",
            data={"file": (io.BytesIO(b"bad"), "notes.txt")},
            content_type="multipart/form-data",
        )
        assert r_bad.status_code == 400

        # List overlays
        r_ls = client.get("/api/ads/overlays")
        assert r_ls.status_code == 200
        assert [o["name"] for o in r_ls.get_json()["overlays"]] == ["instagram.png"]

        # GET /api/ads/events
        r_ev = client.get("/api/ads/events?days_ahead=14&service_date=2026-12-20")
        assert r_ev.status_code == 200
        ev_json = r_ev.get_json()
        assert ev_json["success"] is True
        assert len(ev_json["events"]) == 1

        # Save background and test preview HTML, JSON, and single JPEG
        app_main.ads_builder.save_last_background(bg_bytes, str(tmp_path))
        r_html = client.get("/api/ads/preview?service_date=2026-12-20")
        assert r_html.status_code == 200
        assert "data:image/jpeg;base64," in r_html.get_data(as_text=True)

        r_json = client.get("/api/ads/preview?format=json&service_date=2026-12-20")
        assert r_json.status_code == 200
        pj = r_json.get_json()
        assert pj["stats"]["total_slides"] == 3  # overview + detail + overlay
        assert pj["background_source"] == "last_saved_background"
        assert pj["overlay_source"] == "local_dir"

        r_slide = client.get("/api/ads/preview?slide=1&service_date=2026-12-20")
        assert r_slide.status_code == 200
        assert r_slide.mimetype == "image/jpeg"

        # POST /api/ads/generate
        r_gen = client.post(
            "/api/ads/generate",
            data=json.dumps({"title": "Gottesdienst 20.12.2026", "upload": True, "apply_to_cuelist": True}),
            content_type="application/json",
        )
        assert r_gen.status_code == 200
        gj = r_gen.get_json()
        assert gj["uploaded"]["id"] == "pres-1"
        assert gj["cuelist"]["matched"] is True

        # Delete overlay
        r_del = client.delete("/api/ads/overlays/instagram.png")
        assert r_del.status_code == 200
        assert r_del.get_json()["deleted"] == "instagram.png"


def test_upload_urls_hybrid_churchtools_and_canva_modes(tmp_path, monkeypatch):
    app_main = _load_main_for_test(monkeypatch, tmp_path)
    client = app_main.app.test_client()
    state_file = tmp_path / "sync_state.sqlite"
    bg_bytes = _make_solid_bg((12, 24, 48))
    ov_bytes = _make_transparent_overlay()
    canva_slide = _png_bytes(create_default_background("dark"))

    fake_downloads = {
        "https://cdn.example.org/adsbg.png": bg_bytes,
        "https://cdn.example.org/social.png": ov_bytes,
        "https://cdn.example.org/werbung.pdf": b"%PDF-1.4 fake",
    }

    def fake_get(url, timeout=90):
        resp = MagicMock(content=fake_downloads[url])
        resp.raise_for_status = MagicMock()
        return resp

    with patch.object(app_main, "API_KEY", ""), \
         patch.object(app_main, "STATE_DB", str(state_file)), \
         patch("requests.get", side_effect=fake_get), \
         patch.object(app_main.ct_client, "get_appointments", return_value=_sample_ct_events()), \
         patch.object(app_main.wt_api, "render_presentation_to_images", return_value=[(canva_slide, 1920, 1080)]), \
         patch.object(app_main.wt_api, "upload_media_presentation", return_value={"id": "canva-pres", "name": "Werbung_Test.pdf"}) as mock_legacy_pres, \
         patch.object(app_main.wt_api, "upload_media_presentation_images", return_value={"id": "dyn-pres", "name": "Werbung_Test.pdf", "slides": 4}) as mock_dyn_pres, \
         patch.object(app_main.wt_api, "find_service_by_title_or_date", return_value={"id": "srv-1"}), \
         patch.object(app_main.wt_api, "apply_canva_assets_to_cuelist", return_value={"matched": True}):

        # 1. Legacy "canva" mode stays untouched
        r_canva = client.post(
            "/api/upload-urls",
            data=json.dumps({
                "title": "Gottesdienst 20.12.2026",
                "ads_mode": "canva",
                "files": [{"name": "Werbung_Test.pdf", "url": "https://cdn.example.org/werbung.pdf"}],
            }),
            content_type="application/json",
        )
        assert r_canva.status_code == 200
        mock_legacy_pres.assert_called_once()
        mock_dyn_pres.assert_not_called()

        # 2. Hybrid mode combines Canva slide + CT overview + CT detail + transparent PNG overlay
        r_hyb = client.post(
            "/api/upload-urls",
            data=json.dumps({
                "title": "Gottesdienst 20.12.2026",
                "ads_mode": "hybrid",
                "files": [
                    {"name": "AdsBg_Test.png", "url": "https://cdn.example.org/adsbg.png", "role": "ads_background"},
                    {"name": "Werbung_Test.pdf", "url": "https://cdn.example.org/werbung.pdf"},
                ],
                "overlay_urls": [{"name": "social.png", "url": "https://cdn.example.org/social.png"}],
            }),
            content_type="application/json",
        )
        assert r_hyb.status_code == 200
        hj = r_hyb.get_json()
        assert hj["ads_builder"]["canva_slides"] == 1
        assert hj["ads_builder"]["ct_overview_slides"] == 1
        assert hj["ads_builder"]["ct_detail_slides"] == 1
        assert hj["ads_builder"]["overlay_slides"] == 1
        assert hj["ads_builder"]["total_slides"] == 4
        mock_dyn_pres.assert_called_once()

        # 3. ChurchTools-only mode accepts empty files[] and uses last saved AdsBg
        r_ct = client.post(
            "/api/upload-urls",
            data=json.dumps({
                "title": "Gottesdienst 20.12.2026",
                "ads_mode": "churchtools",
                "files": [],
                "overlay_urls": [{"name": "social.png", "url": "https://cdn.example.org/social.png"}],
            }),
            content_type="application/json",
        )
        assert r_ct.status_code == 200
        cj = r_ct.get_json()
        assert cj["ads_builder"]["background_source"] == "last_saved_background"
        assert cj["ads_builder"]["canva_slides"] == 0
        assert cj["ads_builder"]["total_slides"] == 3
