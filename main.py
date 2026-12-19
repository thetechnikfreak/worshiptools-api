import json
import logging
import os
import queue
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import yaml
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, stream_with_context

from ads_builder import (
    AdsSlideBuilder,
    extract_date_from_title,
    merge_ads_config,
    render_ads_preview_html,
)
from canva_portal import render_portal_html, render_privacy_html, render_terms_html
from ct_client import ChurchToolsClient
from firestore_listener import FirestoreSyncListener
from pusher_live import PresenterLiveMonitor
from sync.domains.services import ServicesSyncDomain
from sync.domains.setlist import SetlistSyncDomain
from sync.domains.songs import SongsSyncDomain
from sync.domains.team import TeamSyncDomain
from sync.state import SyncState
from worshiptools_api import Worshiptools_API

load_dotenv()

app = Flask(__name__)

# API Key security for incoming webhook/API calls
API_KEY = os.environ.get("SYNC_API_KEY", "")
PORTAL_ACCESS_CODE = os.environ.get("PORTAL_ACCESS_CODE", "").strip()
N8N_WEBHOOK_BASE_URL = os.environ.get("N8N_WEBHOOK_BASE_URL", "").rstrip("/")
PORTAL_N8N_SECRET = os.environ.get("PORTAL_N8N_SECRET", "").strip()


def _parse_bool(val, default=True):
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    text = str(val).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _classify_canva_file(name: str, upload_type: str, role: str = ""):
    norm_role = (role or "").strip().lower()
    if norm_role in ("ads_background", "ads_bg", "werbung_bg"):
        return "ads_background"
    if norm_role in ("ads_overlay", "overlay"):
        return "ads_overlay"
    base = os.path.basename(name or "").strip().lower()
    if base.startswith(("adsbg", "ads_bg", "werbungbg", "werbung_bg")):
        return "ads_background"
    if base.startswith(("adsoverlay", "ads_overlay")):
        return "ads_overlay"
    if upload_type == "presentation" or base.startswith("werbung"):
        return "werbung"
    if base.startswith("title") or base.startswith("titel"):
        return "title"
    if base.startswith("predigt"):
        return "predigt"
    if base.startswith("clear"):
        return "clear"
    return None


def _extract_canva_design_id(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    m = re.search(r"canva\.com/design/([A-Za-z0-9_-]+)", text, re.IGNORECASE)
    if m:
        return m.group(1)
    return text


def check_portal_auth():
    expected = PORTAL_ACCESS_CODE or API_KEY
    if not expected:
        return True
    portal_code = request.headers.get("X-Portal-Code", "").strip()
    if portal_code and portal_code == expected:
        return True
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer ") and auth_header[7:].strip() == expected:
        return True
    api_key_header = request.headers.get("X-API-Key", "").strip()
    if api_key_header and api_key_header == expected:
        return True
    if request.args.get("code") == expected:
        return True
    return False

def check_auth():
    if not API_KEY:
        return True  # If no key configured in .env, endpoints remain open
    
    # Check Bearer token in Authorization header
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        if token == API_KEY:
            return True
            
    # Check custom X-API-Key header
    api_key_header = request.headers.get("X-API-Key", "").strip()
    if api_key_header == API_KEY:
        return True
        
    # Check query parameter ?api_key=...
    if request.args.get("api_key") == API_KEY:
        return True
        
    return False

# State and clients
CONFIG_PATH = os.environ.get("CONFIG_PATH", "config.yaml")
STATE_DB = os.environ.get("SYNC_STATE_DB", "/data/sync_state.sqlite")
if STATE_DB.startswith("/data") and not os.path.exists("/data") and os.name == "nt":
    STATE_DB = "data/sync_state.sqlite"

state = SyncState(STATE_DB)
legacy_json = os.environ.get("SYNC_STATE_FILE", "/data/sync_state.json")
if legacy_json.startswith("/data") and not os.path.exists("/data") and os.name == "nt":
    legacy_json = "data/sync_state.json"
state.migrate_from_json(legacy_json)

ct_client = ChurchToolsClient(os.environ.get("CT_URL", ""), os.environ.get("CT_TOKEN", ""))
wt_api = Worshiptools_API(
    os.environ.get("WORSHIPTOOLS_EMAIL") or os.environ.get("WT_EMAIL", ""),
    os.environ.get("WORSHIPTOOLS_PASSWORD") or os.environ.get("WT_PASSWORD", ""),
    os.environ.get("WORSHIPTOOLS_ACCOUNT_ID") or os.environ.get("WT_ACCOUNT_ID", ""),
)
live_monitor = PresenterLiveMonitor(
    wt_api,
    target_machine_id=os.environ.get("WORSHIPTOOLS_TARGET_MACHINE_ID") or None,
)
ads_builder = AdsSlideBuilder()

sync_lock = threading.Lock()
last_sync_result = {}


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _safe_load_config():
    try:
        cfg = load_config()
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _get_data_dir() -> str:
    return os.path.dirname(os.path.abspath(STATE_DB)) or "data"


def _parse_optional_date(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:10]).date()
    except ValueError:
        return extract_date_from_title(text)


def _sanitize_overlay_filename(raw_name: str) -> str:
    base = os.path.basename(str(raw_name or "").strip())
    stem, ext = os.path.splitext(base)
    clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not clean_stem:
        return ""
    if ext.lower() != ".png":
        return ""
    return f"{clean_stem}.png"


def _resolve_ads_background(
    explicit_bytes=None,
    clear_bytes=None,
    background_url=None,
    data_dir=None,
):
    """Resolve Sunday logo-free background bytes using explicit -> URL -> last saved -> Clear -> None."""
    import requests as req

    target_dir = data_dir or _get_data_dir()
    if explicit_bytes:
        return explicit_bytes, False, "request_background"
    if background_url:
        try:
            resp = req.get(str(background_url).strip(), timeout=45)
            resp.raise_for_status()
            ads_builder.save_last_background(resp.content, target_dir)
            return resp.content, False, "background_url"
        except Exception as e:
            logging.warning("Failed to download ads_background_url %s: %s", background_url, e)
    last_saved = ads_builder.load_last_background(target_dir)
    if last_saved:
        return last_saved, False, "last_saved_background"
    if clear_bytes:
        return clear_bytes, True, "clear_fallback"
    return None, False, "default_gradient"


def _build_ads_deck_from_inputs(
    ads_cfg,
    background_bytes=None,
    is_clear_fallback=False,
    canva_slides=None,
    explicit_overlay_bytes=None,
    explicit_overlay_urls=None,
    reference_date=None,
    overrides=None,
    force_refresh_overlays=False,
    data_dir=None,
):
    """Fetch ChurchTools events (gracefully), load transparent overlays, and render an ad deck."""
    target_dir = data_dir or _get_data_dir()
    eff_cfg = dict(ads_cfg)
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                eff_cfg[k] = v

    ct_error = None
    events = []
    meta = {"from_date": "", "to_date": "", "calendars_used": [], "raw_count": 0, "filtered_count": 0}
    try:
        events, meta = ads_builder.fetch_events(
            ct_client=ct_client,
            config=eff_cfg,
            reference_date=reference_date,
        )
    except Exception as e:
        ct_error = str(e)
        logging.warning("ChurchTools appointment fetch failed during ads generation: %s", e)

    overlay_items, overlay_source = ads_builder.load_overlays(
        config=eff_cfg,
        data_dir=target_dir,
        explicit_bytes=explicit_overlay_bytes,
        explicit_urls=explicit_overlay_urls,
        n8n_base_url=N8N_WEBHOOK_BASE_URL,
        n8n_secret=PORTAL_N8N_SECRET,
        force_refresh=force_refresh_overlays,
    )

    window_label = ""
    if meta.get("from_date") and meta.get("to_date"):
        try:
            d0 = datetime.fromisoformat(meta["from_date"]).date()
            d1 = datetime.fromisoformat(meta["to_date"]).date()
            window_label = f"{d0.day:02d}.{d0.month:02d}. – {d1.day:02d}.{d1.month:02d}."
        except ValueError:
            window_label = ""

    result = ads_builder.build_deck(
        events=events,
        background_bytes=background_bytes,
        canva_slides=canva_slides,
        overlay_images=overlay_items,
        config=eff_cfg,
        image_fetcher=ct_client.download_image,
        is_clear_fallback=is_clear_fallback,
        default_theme=str(eff_cfg.get("default_theme") or "dark"),
        window_label=window_label,
    )
    result.stats["overlay_source"] = overlay_source
    if ct_error:
        result.stats["churchtools_error"] = ct_error
    return result, meta, overlay_source


def run_full_sync(dry_run=False, trigger="manual"):
    global last_sync_result
    if not sync_lock.acquire(blocking=False):
        return {"status": "already_running"}

    started_at = datetime.now(ZoneInfo("UTC")).isoformat()
    try:
        config = load_config()
        tz = ZoneInfo(config.get("churchtools", {}).get("sync_timezone", "Europe/Berlin"))
        days_ahead = int(config.get("churchtools", {}).get("sync_days_ahead", 60))
        today = datetime.now(tz).date()
        from_date = today.isoformat()
        to_date = (today + timedelta(days=days_ahead)).isoformat()

        # 1. Services Domain
        services_domain = ServicesSyncDomain(ct_client, wt_api, state, config)
        srv_res = services_domain.sync(from_date, to_date, dry_run=dry_run)

        # 2. Songs Domain
        songs_domain = SongsSyncDomain(ct_client, wt_api, state, config)
        songs_res = songs_domain.sync(dry_run=dry_run)

        # 3. Setlist & Team Domain for linked services
        setlist_domain = SetlistSyncDomain(ct_client, wt_api, state, config)
        team_domain = TeamSyncDomain(ct_client, wt_api, state, config)

        cal_id = ct_client.get_calendar_id_by_name(config.get("churchtools", {}).get("calendar", "Gottesdienst"))
        links = state.get_links("service", active_only=True)
        setlists_res = []
        teams_res = []
        for l in links:
            ct_id = int(l["ct_id"]) if l["ct_id"].isdigit() else None
            wt_id = l["wt_id"]
            if ct_id and cal_id:
                try:
                    s_res = setlist_domain.sync_service_setlist(ct_id, wt_id, cal_id, dry_run=dry_run)
                    setlists_res.append(s_res)
                except Exception as e:
                    err_msg = str(e)
                    setlists_res.append({"ct_event_id": ct_id, "error": err_msg})

                try:
                    t_res = team_domain.sync_service_team(ct_id, wt_id, dry_run=dry_run)
                    teams_res.append(t_res)
                except Exception as e:
                    err_msg = str(e)
                    teams_res.append({"ct_event_id": ct_id, "error": err_msg})

        finished_at = datetime.now(ZoneInfo("UTC")).isoformat()
        summary = {
            "status": "success",
            "trigger": trigger,
            "started_at": started_at,
            "finished_at": finished_at,
            "dry_run": dry_run,
            "services": srv_res,
            "songs": songs_res,
            "setlists": setlists_res,
            "teams": teams_res
        }
        if not dry_run:
            state.record_run(started_at, finished_at, summary)
        last_sync_result = summary
        return summary
    finally:
        sync_lock.release()


firestore_listener = FirestoreSyncListener(
    wt_api,
    on_change=lambda info: run_full_sync(dry_run=False, trigger=info.get("trigger", "firestore")),
    debounce_seconds=float(os.environ.get("FIRESTORE_SYNC_DEBOUNCE_SECONDS", "4")),
    is_sync_running=lambda: sync_lock.locked(),
)


@app.route("/api/sync", methods=["POST", "GET"])
@app.route("/api/sync-churchtools", methods=["POST", "GET"])
def trigger_sync():
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    dry = request.args.get("dry_run") == "1"
    res = run_full_sync(dry_run=dry, trigger="manual")
    return jsonify({"success": True, **res})


@app.route("/api/sync/status", methods=["GET"])
def sync_status():
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    return jsonify({
        "success": True,
        "last_sync": last_sync_result,
        "is_locked": sync_lock.locked(),
        "firestore_listener": firestore_listener.get_status(),
    })

@app.route("/api/upload", methods=["POST"])
def upload_file_endpoint():
    """Uploads a file or image to WorshipTools."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    if "file" not in request.files:
        return jsonify({"success": False, "error": "No file part in the request"}), 400

    uploaded = request.files["file"]
    if uploaded.filename == "":
        return jsonify({"success": False, "error": "No selected file"}), 400

    filename = uploaded.filename
    is_presentation = filename.lower().endswith((".pptx", ".ppt", ".pdf"))
    is_image = filename.lower().endswith((".jpg", ".jpeg", ".png"))
    is_media = request.form.get("media") == "1" or is_image or is_presentation

    name = request.form.get("name")
    if not name:
        name = filename if is_presentation else os.path.splitext(filename)[0]

    try:
        file_bytes = uploaded.read()
        overwrite = _parse_bool(request.form.get("overwrite"), default=True)
        if is_presentation:
            media_id = request.form.get("media_id") or None
            presentation_info = wt_api.upload_media_presentation(
                name=name,
                pptx_bytes=file_bytes,
                media_id=media_id,
                overwrite=overwrite,
            )
            return jsonify({
                "success": True,
                "type": "presentation",
                **presentation_info
            }), 201
        elif is_media:
            # Upload directly into Presenter media library
            media_info = wt_api.upload_media_image(
                name=name,
                image_bytes=file_bytes,
                overwrite=overwrite,
            )
            return jsonify({
                "success": True,
                "type": "media",
                **media_info
            }), 201
        else:
            destination = request.form.get("destination") or None
            content_type = uploaded.content_type or "application/octet-stream"
            storage_path = wt_api.upload_file(
                filename=filename,
                file_bytes=file_bytes,
                destination_path=destination,
                content_type=content_type
            )
            return jsonify({
                "success": True,
                "type": "file",
                "filename": filename,
                "storage_path": storage_path
            }), 201
    except Exception as e:
        logging.error(f"Error uploading file: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/upload-urls", methods=["POST"])
def upload_urls_endpoint():
    """
    Downloads files from URLs (e.g. Canva exports from n8n) and uploads them into WorshipTools.
    Expected JSON:
    {
        "files": [
            { "name": "Title_Ein Zeichen der Hoffnung.png", "url": "https://..." },
            { "name": "Werbung_Ein Zeichen der Hoffnung.pptx", "url": "https://..." }
        ],
        "title": "Optional Title"
    }
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    data = request.get_json(force=True, silent=True) or {}
    files = data.get("files") or []
    ads_cfg = merge_ads_config(_safe_load_config())
    raw_ads_mode = str(data.get("ads_mode") or data.get("adsMode") or ads_cfg["default_mode"]).strip().lower()
    ads_mode = raw_ads_mode if raw_ads_mode in ("canva", "churchtools", "hybrid") else "canva"

    if not files and ads_mode not in ("churchtools", "hybrid"):
        return jsonify({"success": False, "error": "No files provided"}), 400

    overwrite = _parse_bool(data.get("overwrite"), default=True)
    apply_to_cuelist = _parse_bool(data.get("apply_to_cuelist"), default=True)
    raw_cuelist_mode = str(data.get("cuelist_mode") or data.get("cuelistMode") or "").strip().lower()
    if raw_cuelist_mode in ("smart", "append", "none"):
        cuelist_mode = raw_cuelist_mode
    else:
        cuelist_mode = "smart" if apply_to_cuelist else "none"
    cuelist_group = str(data.get("cuelist_group") or data.get("cuelistGroup") or "").strip() or None
    service_id = (data.get("service_id") or "").strip() or None
    set_song_background = _parse_bool(data.get("set_song_background"), default=True)
    set_default_background = _parse_bool(
        data.get("set_default_background", data.get("setDefaultBackground")),
        default=set_song_background,
    )
    auto_advance_loop = _parse_bool(data.get("auto_advance_loop"), default=True)
    upload_ads_background = _parse_bool(
        data.get("upload_ads_background", data.get("uploadAdsBackground")),
        default=False,
    )
    try:
        auto_advance_seconds = int(data.get("auto_advance_seconds", 8))
    except (TypeError, ValueError):
        auto_advance_seconds = 8

    import requests as req
    results = []
    errors = []
    classified_assets = {}
    explicit_default_bg_asset = None
    ads_background_bytes = None
    clear_bytes = None
    explicit_overlay_bytes = []
    canva_werbung_bytes = None
    canva_werbung_name = None
    ads_builder_stats = None
    data_dir = _get_data_dir()

    for f in files:
        name = f.get("name") or "file"
        url = f.get("url")
        if not url:
            continue
        file_role = str(f.get("role") or "").strip().lower()
        file_is_default_bg = file_role == "default_background" or _parse_bool(
            f.get("set_as_default_background", f.get("setAsDefaultBackground")),
            default=False,
        )

        try:
            resp = req.get(url, timeout=90)
            resp.raise_for_status()
            content = resp.content
            lower_name = name.lower()

            if lower_name.endswith((".pptx", ".ppt", ".pdf")):
                slot = _classify_canva_file(name, "presentation", role=file_role)
                if ads_mode in ("churchtools", "hybrid") and slot == "werbung":
                    canva_werbung_bytes = content
                    canva_werbung_name = name
                    continue
                info = wt_api.upload_media_presentation(name=name, pptx_bytes=content, overwrite=overwrite)
                results.append({"name": name, "type": "presentation", **info})
                if slot and info.get("id"):
                    classified_assets[slot] = {"id": info["id"], "name": info.get("name") or name}
            elif lower_name.endswith((".jpg", ".jpeg", ".png")):
                slot = _classify_canva_file(name, "media", role=file_role)
                if slot == "ads_background":
                    ads_background_bytes = content
                    ads_builder.save_last_background(content, data_dir)
                    if not upload_ads_background and not file_is_default_bg:
                        continue
                elif slot == "ads_overlay":
                    explicit_overlay_bytes.append((name, content))
                    continue

                if slot == "clear":
                    clear_bytes = content

                clean_name = os.path.splitext(name)[0]
                info = wt_api.upload_media_image(name=clean_name, image_bytes=content, overwrite=overwrite)
                results.append({"name": name, "type": "media", **info})
                if slot in ("title", "predigt", "clear", "werbung") and info.get("id"):
                    classified_assets[slot] = {"id": info["id"], "name": info.get("name") or clean_name}
                if file_is_default_bg and info.get("id"):
                    explicit_default_bg_asset = {"id": info["id"], "name": info.get("name") or clean_name}
            else:
                slot = _classify_canva_file(name, "file", role=file_role)
                if slot == "ads_overlay":
                    explicit_overlay_bytes.append((name, content))
                    continue
                if slot == "ads_background":
                    ads_background_bytes = content
                    ads_builder.save_last_background(content, data_dir)
                    continue
                storage_path = wt_api.upload_file(filename=name, file_bytes=content)
                results.append({"name": name, "type": "file", "storage_path": storage_path})
        except Exception as e:
            logging.error(f"Error uploading {name} from {url}: {e}", exc_info=True)
            errors.append({"name": name, "error": str(e)})

    if ads_mode in ("churchtools", "hybrid"):
        try:
            bg_bytes, is_clear_fallback, bg_source = _resolve_ads_background(
                explicit_bytes=ads_background_bytes,
                clear_bytes=clear_bytes,
                background_url=data.get("ads_background_url") or data.get("adsBackgroundUrl"),
                data_dir=data_dir,
            )
            canva_slides = None
            if ads_mode == "hybrid" and canva_werbung_bytes:
                canva_slides = wt_api.render_presentation_to_images(
                    name=canva_werbung_name or "Werbung.pdf",
                    pptx_bytes=canva_werbung_bytes,
                )

            overrides = {}
            if data.get("ads_days_ahead") is not None:
                try:
                    overrides["days_ahead"] = int(data.get("ads_days_ahead"))
                except (TypeError, ValueError):
                    pass
            if data.get("ads_calendars") is not None:
                overrides["calendars"] = data.get("ads_calendars")
            if data.get("ads_detail_mode") is not None:
                overrides["detail_mode"] = str(data.get("ads_detail_mode")).strip().lower()
            if data.get("ads_include_overview") is not None:
                overrides["include_overview"] = _parse_bool(data.get("ads_include_overview"), default=True)
            if isinstance(data.get("ads_slide_order"), list) and data.get("ads_slide_order"):
                overrides["slide_order"] = data.get("ads_slide_order")

            ref_date = _parse_optional_date(data.get("service_date") or data.get("title") or "")
            deck, _meta, _ov_source = _build_ads_deck_from_inputs(
                ads_cfg=ads_cfg,
                background_bytes=bg_bytes,
                is_clear_fallback=is_clear_fallback,
                canva_slides=canva_slides,
                explicit_overlay_bytes=explicit_overlay_bytes or None,
                explicit_overlay_urls=data.get("overlay_urls") or data.get("overlayUrls"),
                reference_date=ref_date,
                overrides=overrides,
                force_refresh_overlays=_parse_bool(data.get("refresh_overlays"), default=False),
                data_dir=data_dir,
            )
            ads_builder_stats = {**deck.stats, "ads_mode": ads_mode, "background_source": bg_source}

            if deck.slides:
                safe_title = re.sub(r'[\\/:*?"<>|]+', "", str(data.get("title") or "Termine")).strip() or "Termine"
                pres_name = canva_werbung_name or f"Werbung_{safe_title}.pdf"
                info = wt_api.upload_media_presentation_images(
                    name=pres_name,
                    slide_images=deck.slides,
                    overwrite=overwrite,
                    is_pdf=True,
                )
                results.append({"name": pres_name, "type": "presentation", **info})
                if info.get("id"):
                    classified_assets["werbung"] = {"id": info["id"], "name": info.get("name") or pres_name}
        except Exception as e:
            logging.error(f"Error building dynamic ads presentation: {e}", exc_info=True)
            errors.append({"name": "ads_builder", "error": str(e)})

    cuelist_result = None
    cuelist_error = None
    if cuelist_mode == "smart" and classified_assets:
        try:
            matched = wt_api.find_service_by_title_or_date(
                title=data.get("title") or "",
                service_id=service_id,
            )
            if matched and matched.get("id"):
                cuelist_result = wt_api.apply_canva_assets_to_cuelist(
                    service_id=matched["id"],
                    assets=classified_assets,
                    auto_advance_seconds=auto_advance_seconds,
                    auto_advance_loop=auto_advance_loop,
                    set_song_background=set_song_background,
                )
            else:
                cuelist_result = {"matched": False}
        except Exception as e:
            logging.error(f"Error applying uploaded assets to cuelist: {e}", exc_info=True)
            cuelist_error = str(e)
    elif cuelist_mode == "append":
        append_items = [r for r in results if r.get("type") in ("media", "presentation") and r.get("id")]
        if append_items:
            try:
                matched = wt_api.find_service_by_title_or_date(
                    title=data.get("title") or "",
                    service_id=service_id,
                )
                if matched and matched.get("id"):
                    cuelist_result = wt_api.append_assets_to_cuelist(
                        service_id=matched["id"],
                        items=append_items,
                        group_name=cuelist_group,
                        auto_advance_seconds=auto_advance_seconds,
                        auto_advance_loop=auto_advance_loop,
                    )
                else:
                    cuelist_result = {"matched": False}
            except Exception as e:
                logging.error(f"Error appending uploaded assets to cuelist: {e}", exc_info=True)
                cuelist_error = str(e)

    default_background_result = None
    default_background_error = None
    default_bg_target = explicit_default_bg_asset or (
        classified_assets.get("clear") if set_default_background else None
    )
    if default_bg_target and default_bg_target.get("id"):
        try:
            wt_api.set_default_service_background(default_bg_target["id"])
            default_background_result = {
                "media_id": default_bg_target["id"],
                "name": default_bg_target["name"],
                "updated": True,
            }
        except Exception as e:
            logging.error(f"Error setting default service background: {e}", exc_info=True)
            default_background_error = str(e)

    response_payload = {
        "success": len(errors) == 0,
        "count": len(results),
        "uploaded": results,
        "errors": errors if errors else None,
        "cuelist": cuelist_result,
        "default_background": default_background_result,
    }
    if cuelist_error:
        response_payload["cuelist_error"] = cuelist_error
    if default_background_error:
        response_payload["default_background_error"] = default_background_error
    if ads_builder_stats is not None:
        response_payload["ads_builder"] = ads_builder_stats

    return jsonify(response_payload), (200 if len(results) > 0 else 500)


@app.route("/api/worshiptools/cuelists", methods=["GET"])
def get_worshiptools_cuelists():
    """Return upcoming WorshipTools services/cuelists for dropdowns and auto-matching."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        include_past = request.args.get("include_past") == "1"
        rows = int(request.args.get("rows", 50))
        services = wt_api.list_upcoming_services(include_past=include_past, rows=rows)
        return jsonify({"success": True, "count": len(services), "services": services})
    except Exception as e:
        logging.error(f"Error listing WorshipTools cuelists: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/storage/stats", methods=["GET"])
def get_storage_stats_endpoint():
    """Return WorshipTools cloud storage usage and quota."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        stats = wt_api.get_storage_stats()
        used = stats.get("used_bytes")
        quota = stats.get("quota_bytes")
        percent_used = None
        if isinstance(used, int) and isinstance(quota, int) and quota > 0:
            percent_used = round((used / quota) * 100, 1)
        return jsonify({"success": True, **stats, "percent_used": percent_used})
    except Exception as e:
        logging.error(f"Error fetching storage stats: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/canva", methods=["GET"])
@app.route("/portal", methods=["GET"])
def canva_portal_page():
    html = render_portal_html(
        auth_required=bool(PORTAL_ACCESS_CODE or API_KEY),
        n8n_configured=bool(N8N_WEBHOOK_BASE_URL),
    )
    return Response(html, mimetype="text/html")


@app.route("/canva/privacy", methods=["GET"])
def canva_privacy_page():
    return Response(render_privacy_html(), mimetype="text/html")


@app.route("/canva/terms", methods=["GET"])
def canva_terms_page():
    return Response(render_terms_html(), mimetype="text/html")


@app.route("/api/portal/services", methods=["GET"])
def portal_services():
    if not check_portal_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        services = wt_api.list_upcoming_services(include_past=False, rows=50)
        return jsonify({"success": True, "services": services})
    except Exception as e:
        logging.error(f"Portal services error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


def _format_n8n_error(resp) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("message") or data.get("error") or ""
            if detail:
                return f"n8n HTTP {resp.status_code}: {detail}"
    except ValueError:
        pass
    snippet = (resp.text or "").strip()[:250]
    return f"n8n HTTP {resp.status_code}: {snippet}" if snippet else f"n8n HTTP {resp.status_code}"


@app.route("/api/portal/designs", methods=["GET"])
def portal_designs():
    if not check_portal_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    if not N8N_WEBHOOK_BASE_URL:
        return jsonify({"success": False, "error": "N8N_WEBHOOK_BASE_URL is not configured"}), 503
    import requests as req
    try:
        headers = {}
        if PORTAL_N8N_SECRET:
            headers["X-Portal-Secret"] = PORTAL_N8N_SECRET
        resp = req.get(f"{N8N_WEBHOOK_BASE_URL}/canva-designs", headers=headers, timeout=30)
        if not resp.ok:
            err_msg = _format_n8n_error(resp)
            logging.error("Portal designs proxy error: %s", err_msg)
            return jsonify({"success": False, "error": err_msg}), 502
        payload = resp.json()
        designs = payload.get("designs", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        return jsonify({"success": True, "designs": designs})
    except Exception as e:
        logging.error(f"Portal designs proxy error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 502


@app.route("/api/portal/streams", methods=["GET"])
def portal_streams():
    if not check_portal_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    if not N8N_WEBHOOK_BASE_URL:
        return jsonify({"success": False, "error": "N8N_WEBHOOK_BASE_URL is not configured"}), 503
    import requests as req
    try:
        headers = {}
        if PORTAL_N8N_SECRET:
            headers["X-Portal-Secret"] = PORTAL_N8N_SECRET
        resp = req.get(f"{N8N_WEBHOOK_BASE_URL}/canva-streams", headers=headers, timeout=30)
        if not resp.ok:
            err_msg = _format_n8n_error(resp)
            logging.error("Portal streams proxy error: %s", err_msg)
            return jsonify({"success": False, "error": err_msg}), 502
        payload = resp.json()
        streams = payload.get("streams", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        return jsonify({"success": True, "streams": streams})
    except Exception as e:
        logging.error(f"Portal streams proxy error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 502


@app.route("/api/portal/publish", methods=["POST"])
def portal_publish():
    if not check_portal_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    if not N8N_WEBHOOK_BASE_URL:
        return jsonify({"success": False, "error": "N8N_WEBHOOK_BASE_URL is not configured"}), 503

    data = request.get_json(force=True, silent=True) or {}
    design_id = _extract_canva_design_id(data.get("designId") or data.get("design_id") or "")
    if not design_id:
        return jsonify({"success": False, "error": "Missing designId"}), 400

    try:
        auto_advance_seconds = int(data.get("auto_advance_seconds", data.get("autoAdvanceSeconds", 8)))
    except (TypeError, ValueError):
        auto_advance_seconds = 8

    set_song_background = _parse_bool(data.get("set_song_background", data.get("setSongBackground")), default=True)
    forward_payload = {
        "designId": design_id,
        "title": str(data.get("title") or "Design"),
        "service_id": (data.get("service_id") or data.get("serviceId") or "").strip() or None,
        "overwrite": _parse_bool(data.get("overwrite"), default=True),
        "apply_to_cuelist": _parse_bool(data.get("apply_to_cuelist", data.get("applyToCuelist")), default=True),
        "auto_advance_seconds": auto_advance_seconds,
        "auto_advance_loop": _parse_bool(data.get("auto_advance_loop", data.get("autoAdvanceLoop")), default=True),
        "set_song_background": set_song_background,
        "set_default_background": _parse_bool(
            data.get("set_default_background", data.get("setDefaultBackground")),
            default=set_song_background,
        ),
        "publishThumbnail": _parse_bool(data.get("publishThumbnail", data.get("publish_thumbnail")), default=False),
        "videoId": (data.get("videoId") or data.get("video_id") or "").strip() or None,
        "thumbnailPage": int(data.get("thumbnailPage", 1) or 1),
    }
    raw_ads_mode = data.get("ads_mode") or data.get("adsMode")
    if raw_ads_mode:
        forward_payload["ads_mode"] = str(raw_ads_mode).strip().lower()

    import requests as req
    try:
        headers = {"Content-Type": "application/json"}
        if PORTAL_N8N_SECRET:
            headers["X-Portal-Secret"] = PORTAL_N8N_SECRET
        resp = req.post(
            f"{N8N_WEBHOOK_BASE_URL}/canva-download",
            headers=headers,
            json=forward_payload,
            timeout=180,
        )
        try:
            body = resp.json()
        except ValueError:
            body = {"ok": resp.ok, "error": resp.text[:500]}
        return jsonify(body), resp.status_code
    except Exception as e:
        logging.error(f"Portal publish proxy error: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 502


@app.route("/api/ads/events", methods=["GET"])
def ads_events_endpoint():
    """Return filtered upcoming ChurchTools appointments used by the ads slide builder."""
    if not (check_auth() or check_portal_auth()):
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        ads_cfg = merge_ads_config(_safe_load_config())
        overrides = {}
        if request.args.get("days_ahead"):
            overrides["days_ahead"] = int(request.args.get("days_ahead"))
        cals_arg = (request.args.get("calendars") or "").strip()
        if cals_arg:
            overrides["calendars"] = [c.strip() for c in cals_arg.split(",") if c.strip()]
        ref_date = _parse_optional_date(request.args.get("service_date") or request.args.get("date"))
        events, meta = ads_builder.fetch_events(
            ct_client=ct_client,
            config=ads_cfg,
            reference_date=ref_date,
            overrides=overrides,
        )
        return jsonify({"success": True, **meta, "events": events})
    except Exception as e:
        logging.error(f"Error fetching ads events: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/ads/preview", methods=["GET"])
def ads_preview_endpoint():
    """Render a preview gallery (HTML), JSON metadata, or single JPEG slide for the ads deck."""
    if not (check_auth() or check_portal_auth()):
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        ads_cfg = merge_ads_config(_safe_load_config())
        overrides = {}
        if request.args.get("days_ahead"):
            overrides["days_ahead"] = int(request.args.get("days_ahead"))
        if request.args.get("detail_mode"):
            overrides["detail_mode"] = request.args.get("detail_mode").strip().lower()
        if request.args.get("include_overview") is not None:
            overrides["include_overview"] = _parse_bool(request.args.get("include_overview"), default=True)
        cals_arg = (request.args.get("calendars") or "").strip()
        if cals_arg:
            overrides["calendars"] = [c.strip() for c in cals_arg.split(",") if c.strip()]
        ref_date = _parse_optional_date(request.args.get("service_date") or request.args.get("date"))
        force_refresh = _parse_bool(request.args.get("refresh"), default=False)

        bg_bytes, is_clear_fallback, bg_source = _resolve_ads_background(
            background_url=request.args.get("background_url") or None,
            data_dir=_get_data_dir(),
        )
        deck, meta, overlay_source = _build_ads_deck_from_inputs(
            ads_cfg=ads_cfg,
            background_bytes=bg_bytes,
            is_clear_fallback=is_clear_fallback,
            reference_date=ref_date,
            overrides=overrides,
            force_refresh_overlays=force_refresh,
            data_dir=_get_data_dir(),
        )

        slide_param = request.args.get("slide")
        if slide_param is not None:
            try:
                slide_idx = int(slide_param)
            except ValueError:
                return jsonify({"success": False, "error": "Invalid slide index"}), 400
            if slide_idx < 1 or slide_idx > len(deck.slides):
                return jsonify({"success": False, "error": "Slide index out of range"}), 404
            return Response(deck.slides[slide_idx - 1][0], mimetype="image/jpeg")

        if (request.args.get("format") or "").strip().lower() == "json":
            return jsonify({
                "success": True,
                "stats": deck.stats,
                "labels": deck.labels,
                "background_source": bg_source,
                "overlay_source": overlay_source,
                **meta,
            })

        html_doc = render_ads_preview_html(
            result=deck,
            meta=meta,
            overlay_source=overlay_source,
            background_source=bg_source,
            query_params={
                "days_ahead": str(overrides.get("days_ahead", ads_cfg.get("days_ahead", 21))),
                "detail_mode": str(overrides.get("detail_mode", ads_cfg.get("detail_mode", "rich"))),
            },
        )
        return Response(html_doc, mimetype="text/html")
    except Exception as e:
        logging.error(f"Error rendering ads preview: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/ads/generate", methods=["POST"])
def ads_generate_endpoint():
    """Standalone ChurchTools + transparent-PNG ads deck generator and WorshipTools uploader."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    try:
        data = request.get_json(force=True, silent=True) or {}
        ads_cfg = merge_ads_config(_safe_load_config())
        overrides = {}
        if data.get("days_ahead") is not None:
            overrides["days_ahead"] = int(data.get("days_ahead"))
        if data.get("calendars") is not None:
            overrides["calendars"] = data.get("calendars")
        if data.get("detail_mode") is not None:
            overrides["detail_mode"] = str(data.get("detail_mode")).strip().lower()
        if data.get("include_overview") is not None:
            overrides["include_overview"] = _parse_bool(data.get("include_overview"), default=True)
        if isinstance(data.get("slide_order"), list) and data.get("slide_order"):
            overrides["slide_order"] = data.get("slide_order")

        ref_date = _parse_optional_date(data.get("service_date") or data.get("title") or "")
        bg_bytes, is_clear_fallback, bg_source = _resolve_ads_background(
            background_url=data.get("background_url") or data.get("ads_background_url"),
            data_dir=_get_data_dir(),
        )
        deck, meta, overlay_source = _build_ads_deck_from_inputs(
            ads_cfg=ads_cfg,
            background_bytes=bg_bytes,
            is_clear_fallback=is_clear_fallback,
            explicit_overlay_urls=data.get("overlay_urls") or data.get("overlayUrls"),
            reference_date=ref_date,
            overrides=overrides,
            force_refresh_overlays=_parse_bool(data.get("refresh_overlays"), default=False),
            data_dir=_get_data_dir(),
        )

        upload = _parse_bool(data.get("upload"), default=True)
        apply_to_cuelist = _parse_bool(data.get("apply_to_cuelist"), default=True)
        overwrite = _parse_bool(data.get("overwrite"), default=True)
        service_id = (data.get("service_id") or "").strip() or None
        auto_advance_loop = _parse_bool(data.get("auto_advance_loop"), default=True)
        try:
            auto_advance_seconds = int(data.get("auto_advance_seconds", 8))
        except (TypeError, ValueError):
            auto_advance_seconds = 8

        raw_name = str(data.get("name") or "").strip()
        if not raw_name:
            safe_title = re.sub(r'[\\/:*?"<>|]+', "", str(data.get("title") or "Termine")).strip() or "Termine"
            raw_name = f"Werbung_{safe_title}.pdf"

        uploaded_info = None
        cuelist_result = None
        if upload and deck.slides:
            uploaded_info = wt_api.upload_media_presentation_images(
                name=raw_name,
                slide_images=deck.slides,
                overwrite=overwrite,
                is_pdf=True,
            )
            if apply_to_cuelist and uploaded_info.get("id"):
                matched = wt_api.find_service_by_title_or_date(
                    title=str(data.get("title") or ""),
                    service_id=service_id,
                )
                if matched and matched.get("id"):
                    cuelist_result = wt_api.apply_canva_assets_to_cuelist(
                        service_id=matched["id"],
                        assets={"werbung": {"id": uploaded_info["id"], "name": uploaded_info.get("name") or raw_name}},
                        auto_advance_seconds=auto_advance_seconds,
                        auto_advance_loop=auto_advance_loop,
                        set_song_background=False,
                    )
                else:
                    cuelist_result = {"matched": False}

        return jsonify({
            "success": True,
            "stats": {**deck.stats, "background_source": bg_source, "overlay_source": overlay_source},
            "labels": deck.labels,
            "uploaded": uploaded_info,
            "cuelist": cuelist_result,
            **meta,
        })
    except Exception as e:
        logging.error(f"Error generating ads deck: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/ads/overlays", methods=["GET"])
def ads_overlays_list():
    """List local fallback transparent PNG overlays."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    ads_cfg = merge_ads_config(_safe_load_config())
    folder = ads_builder.get_overlay_dir(ads_cfg, _get_data_dir())
    files = []
    if os.path.isdir(folder):
        for fname in sorted(os.listdir(folder)):
            if fname.lower().endswith(".png"):
                fpath = os.path.join(folder, fname)
                if os.path.isfile(fpath):
                    files.append({"name": fname, "size": os.path.getsize(fpath)})
    return jsonify({"success": True, "directory": folder, "overlays": files})


@app.route("/api/ads/overlays", methods=["POST"])
def ads_overlays_upload():
    """Upload a transparent PNG overlay into the local fallback overlay folder."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    if "file" not in request.files:
        return jsonify({"success": False, "error": "No file part in the request"}), 400
    uploaded = request.files["file"]
    desired_name = request.form.get("name") or uploaded.filename or ""
    safe_name = _sanitize_overlay_filename(desired_name)
    if not safe_name:
        return jsonify({"success": False, "error": "Only valid .png filenames are allowed"}), 400
    ads_cfg = merge_ads_config(_safe_load_config())
    folder = ads_builder.get_overlay_dir(ads_cfg, _get_data_dir())
    os.makedirs(folder, exist_ok=True)
    data = uploaded.read()
    if not data:
        return jsonify({"success": False, "error": "Uploaded file is empty"}), 400
    out_path = os.path.join(folder, safe_name)
    with open(out_path, "wb") as fp:
        fp.write(data)
    return jsonify({"success": True, "name": safe_name, "size": len(data)}), 201


@app.route("/api/ads/overlays/<path:filename>", methods=["DELETE"])
def ads_overlays_delete(filename):
    """Delete a local fallback transparent PNG overlay by filename."""
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401
    safe_name = _sanitize_overlay_filename(filename)
    if not safe_name or safe_name != os.path.basename(filename):
        return jsonify({"success": False, "error": "Invalid overlay filename"}), 400
    ads_cfg = merge_ads_config(_safe_load_config())
    folder = ads_builder.get_overlay_dir(ads_cfg, _get_data_dir())
    target = os.path.join(folder, safe_name)
    if not os.path.isfile(target):
        return jsonify({"success": False, "error": "Overlay not found"}), 404
    os.unlink(target)
    return jsonify({"success": True, "deleted": safe_name})

_service_type_names = {}

def get_wt_service_type_names(force_refresh=False):
    global _service_type_names
    if _service_type_names and not force_refresh:
        return _service_type_names
    try:
        resp = wt_api.get("meta/service-types")
        if isinstance(resp, list):
            items = resp
        elif isinstance(resp, dict):
            items = resp.get("data") or resp.get("docs") or resp.get("response", {}).get("docs", [])
        else:
            items = []
        _service_type_names = {str(t["id"]): str(t["name"]) for t in items if isinstance(t, dict) and "id" in t and "name" in t}
    except Exception as e:
        logging.warning(f"Failed to fetch WT service types: {e}")
    return _service_type_names

@app.route("/api/churchtools/services", methods=["GET"])
@app.route("/api/churchtools/new-services", methods=["GET"])
def get_churchtools_services():
    """
    Fetches upcoming services from ChurchTools (ChurchTools API line).
    Returns:
      id, appointment_id, type (title), subtitle, name, date, has_subtitle, source='churchtools'.
    Query params:
      ?filter_subtitle=1: Return only services with a subtitle.
      ?all=1 / ?force=1: Bypass seen filter.
      ?days=60: Number of days ahead (default 60).
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    try:
        force_all = request.args.get("all") == "1" or request.args.get("force") == "1"
        filter_sub = request.args.get("filter_subtitle") == "1"
        days_ahead = int(request.args.get("days", 60))

        now = datetime.now(timezone.utc)
        from_date = now.strftime("%Y-%m-%d")
        to_date = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

        events = ct_client.get_events(from_date=from_date, to_date=to_date)
        result = []
        apt_cache = {}
        try:
            fact_names = ct_client.get_fact_names()
        except Exception as e:
            logging.warning(f"Could not load ChurchTools fact definitions: {e}")
            fact_names = {}

        for ev in events:
            ev_id = ev.get("id")
            app_id = ev.get("appointmentId")
            cal_id = ev.get("calendar", {}).get("domainIdentifier") or 2
            if not app_id:
                continue

            if app_id not in apt_cache:
                apt = ct_client.get_appointment(int(cal_id), int(app_id))
                apt_cache[app_id] = apt or {}
            apt = apt_cache[app_id]

            subtitle = apt.get("subtitle") or ""
            subtitle = str(subtitle).strip() if subtitle else ""
            has_sub = bool(subtitle)

            if filter_sub and not has_sub:
                continue

            event_type = apt.get("title") or ev.get("name") or "Gottesdienst"
            start_date = ev.get("startDate")

            # Skip services that started in the past (YouTube & live streaming require future dates)
            future_only = request.args.get("future_only", "1") == "1" and request.args.get("past") != "1"
            if future_only and start_date:
                try:
                    ev_dt = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
                    if ev_dt < now:
                        continue
                except Exception:
                    pass

            seen_key = f"ct:{ev_id}:{subtitle}"
            legacy_key = f"ct:{ev_id}:{subtitle}:{start_date}"
            if not force_all and (state.is_seen("ct_new_services", seen_key) or state.is_seen("ct_new_services", legacy_key)):
                continue

            # Check if this service was seen before with an empty or different subtitle
            was_seen_empty = state.is_seen("ct_new_services", f"ct:{ev_id}:") or state.is_seen("ct_new_services", f"ct:{ev_id}::{start_date}")

            facts = ct_client.get_event_facts(ev_id, fact_names)
            livestream_val = str(next((v for k, v in facts.items() if k.lower() == "livestream" or str(v).lower() in ("live gestreamt", "nicht live")), "") or "").lower()
            item = {
                "id": ev_id,
                "appointment_id": app_id,
                "facts": facts,
                # "nicht live" must not count as live
                "livestream": bool(livestream_val) and not livestream_val.startswith(("nicht", "nein", "no", "false", "0")),
                "type": event_type,
                "title": event_type,
                "subtitle": subtitle,
                "name": subtitle,
                "has_subtitle": has_sub,
                "is_subtitle_update": bool(has_sub and was_seen_empty),
                "date": [start_date],
                "source": "churchtools"
            }
            result.append(item)

            if not force_all:
                state.mark_seen("ct_new_services", seen_key)
                state.mark_seen("ct_new_services", legacy_key)

        return jsonify({
            "success": True,
            "source": "churchtools",
            "count": len(result),
            "services": result
        })
    except Exception as e:
        logging.error(f"Error fetching ChurchTools services: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/worshiptools/services", methods=["GET"])
@app.route("/api/worshiptools/new-services", methods=["GET"])
def get_worshiptools_services():
    """
    Fetches upcoming single services from WorshipTools (WorshipTools API line).
    Returns:
      id, type, subtitle, name, date, has_subtitle, source='worshiptools'.
    Query params:
      ?filter_subtitle=1: Return only services with a subtitle.
      ?all=1 / ?force=1: Bypass seen filter.
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    try:
        force_all = request.args.get("all") == "1" or request.args.get("force") == "1"
        filter_sub = request.args.get("filter_subtitle") == "1"

        now = datetime.now(timezone.utc)
        today_str = now.strftime("%Y-%m-%d")

        type_names = get_wt_service_type_names()
        resp = wt_api.get("service", params={"past": "hidden", "today": today_str, "rows": 100})
        docs = resp.get("response", {}).get("docs", []) if isinstance(resp, dict) else []

        result = []
        for s in docs:
            wt_id = str(s.get("id"))
            times = s.get("times") or []
            if not times or len(times) > 3:
                # Skip invalid or multi-date service containers
                continue

            type_id = str(s.get("type", ""))
            type_name = type_names.get(type_id, type_id or "Gottesdienst")
            name = (s.get("name") or "").strip()
            has_sub = bool(name)

            if filter_sub and not has_sub:
                continue

            start_date = times[0]

            # Skip services that started in the past (YouTube & live streaming require future dates)
            future_only = request.args.get("future_only", "1") == "1" and request.args.get("past") != "1"
            if future_only and start_date:
                try:
                    wt_dt = datetime.fromisoformat(start_date)
                    if wt_dt.tzinfo is None:
                        if wt_dt < datetime.now():
                            continue
                    elif wt_dt < now:
                        continue
                except Exception:
                    pass

            seen_key = f"wt:{wt_id}:{name}"
            legacy_key = f"wt:{wt_id}:{name}:{start_date}"
            if not force_all and (state.is_seen("wt_new_services", seen_key) or state.is_seen("wt_new_services", legacy_key)):
                continue

            was_seen_empty = state.is_seen("wt_new_services", f"wt:{wt_id}:") or state.is_seen("wt_new_services", f"wt:{wt_id}::{start_date}")

            item = {
                "id": wt_id,
                "type": type_name,
                "title": type_name,
                "subtitle": name,
                "name": name,
                "has_subtitle": has_sub,
                "is_subtitle_update": bool(has_sub and was_seen_empty),
                "date": times,
                "source": "worshiptools"
            }
            result.append(item)

            if not force_all:
                state.mark_seen("wt_new_services", seen_key)
                state.mark_seen("wt_new_services", legacy_key)

        return jsonify({
            "success": True,
            "source": "worshiptools",
            "count": len(result),
            "services": result
        })
    except Exception as e:
        logging.error(f"Error fetching WorshipTools services: {e}", exc_info=True)
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/new-services", methods=["GET"])
def get_new_services():
    """
    Combined services endpoint for n8n.
    Pass ?source=worshiptools to use WorshipTools line,
    default uses ChurchTools line.
    """
    source = request.args.get("source", "churchtools").lower()
    if source == "worshiptools":
        return get_worshiptools_services()
    return get_churchtools_services()

@app.route("/api/state/seen", methods=["DELETE", "POST"])
def delete_state_seen():
    """
    Remove seen records from the database so services/items trigger again.
    Params:
      ?id=62 (deletes any key matching :62: or ending in :62)
      ?key=ct:62:... (exact or pattern)
      ?namespace=ct_new_services | wt_new_services
      ?all=1 (clears entire namespace)
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    ns = request.args.get("namespace") or None
    item_id = request.args.get("id") or None
    key = request.args.get("key") or None
    clear_all = request.args.get("all") == "1"

    if clear_all:
        count = state.delete_seen(namespace=ns)
    elif item_id:
        count = state.delete_seen(namespace=ns, key_pattern=f"%:{item_id}:%")
        count += state.delete_seen(namespace=ns, key_pattern=f"%:{item_id}")
    elif key:
        count = state.delete_seen(namespace=ns, key_pattern=key)
    else:
        return jsonify({"success": False, "error": "Provide ?id=..., ?key=..., or ?all=1"}), 400

    return jsonify({"success": True, "deleted_count": count})

@app.route("/api/state/link", methods=["DELETE", "POST"])
def delete_state_link():
    """
    Remove a linked item (service or song) from the database so it can be re-linked.
    Params:
      ?domain=service | song (default: service)
      ?ct_id=...
      ?wt_id=...
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    domain = request.args.get("domain", "service")
    ct_id = request.args.get("ct_id") or None
    wt_id = request.args.get("wt_id") or None

    if not ct_id and not wt_id:
        return jsonify({"success": False, "error": "Provide ?ct_id=... or ?wt_id=..."}), 400

    count = state.delete_link_permanently(domain=domain, ct_id=ct_id, wt_id=wt_id)
    return jsonify({"success": True, "deleted_count": count})

@app.route("/api/live/state", methods=["GET"])
def get_live_state():
    """
    Returns the current live cue/slide state from WorshipTools Presenter via Pusher.
    Query params:
      ?machine_id=<id>: Select a specific Presenter desktop machine.
      ?refresh=1: Send client-command 'activate' and wait briefly for fresh state.
      ?include_raw=1: Include raw client_event, slides, and cuelist payloads.
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    machine_id = request.args.get("machine_id") or None
    include_raw = request.args.get("include_raw") == "1"
    refresh = request.args.get("refresh") == "1"

    was_connected = live_monitor.get_state().get("connected", False)
    live_monitor.ensure_started()
    if not was_connected:
        live_monitor.wait_until_connected(timeout=2.0)

    state_data = live_monitor.get_state(
        machine_id=machine_id,
        include_raw=include_raw,
        refresh=refresh,
    )
    return jsonify({"success": True, **state_data})


@app.route("/api/live/command", methods=["POST"])
def send_live_command():
    """
    Send a remote-control client-command to WorshipTools Presenter via Pusher.
    JSON body:
      { "action": "next" | "previous" | "activate" | "clearScreen" | "fireCue" | "fireSlide" | "alert" | "stageAlert" | "media",
        "machine_id": "<optional>",
        "params": { ... }  # optional; top-level extra fields are also forwarded as params }
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "JSON object body required."}), 400

    action = data.get("action")
    if not action or not isinstance(action, str):
        return jsonify({"success": False, "error": "Missing required string field 'action'."}), 400

    machine_id = data.get("machine_id") or None
    params = {}
    if isinstance(data.get("params"), dict):
        params.update(data["params"])
    for k, v in data.items():
        if k not in ("action", "machine_id", "params"):
            params[k] = v

    was_connected = live_monitor.get_state().get("connected", False)
    live_monitor.ensure_started()
    if not was_connected:
        live_monitor.wait_until_connected(timeout=2.0)

    try:
        result = live_monitor.send_command(action=action, params=params, machine_id=machine_id)
        return jsonify({"success": True, **result})
    except ValueError as e:
        return jsonify({"success": False, "error": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"success": False, "error": str(e)}), 409


@app.route("/api/live/stream", methods=["GET"])
def stream_live_state():
    """
    Stream live Presenter state changes over Server-Sent Events (SSE).
    Query params:
      ?machine_id=<id>: Select a specific Presenter desktop machine.
    """
    if not check_auth():
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    machine_id = request.args.get("machine_id") or None
    live_monitor.ensure_started()

    def generate():
        q = live_monitor.subscribe_updates()
        try:
            initial = {"success": True, **live_monitor.get_state(machine_id=machine_id)}
            yield f"event: state\ndata: {json.dumps(initial)}\n\n"
            while True:
                try:
                    q.get(timeout=15.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break
                payload = {"success": True, **live_monitor.get_state(machine_id=machine_id)}
                yield f"event: state\ndata: {json.dumps(payload)}\n\n"
        finally:
            live_monitor.unsubscribe_updates(q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )

def _background_loop():
    while True:
        try:
            config = load_config()
            interval = int(config.get("sync", {}).get("interval_seconds", 900))
            run_full_sync(dry_run=False, trigger="scheduled")
        except Exception as e:
            logging.error(f"Background sync error: {e}", exc_info=True)
            interval = 60
        time.sleep(interval)
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    # Start background sync thread only when running directly
    threading.Thread(target=_background_loop, daemon=True).start()
    if os.environ.get("ENABLE_FIRESTORE_LISTENER", "1") != "0":
        firestore_listener.ensure_started()
    if os.environ.get("ENABLE_LIVE_MONITOR", "1") != "0":
        live_monitor.ensure_started()

    port = int(os.environ.get("PORT", 5000))

    try:
        from waitress import serve
        logging.info(f"Starting production server on port {port}...")
        serve(app, host='0.0.0.0', port=port, threads=16)
    except ImportError:
        logging.warning("waitress not installed, falling back to Flask dev server")
        app.run(host='0.0.0.0', port=port)
    except KeyboardInterrupt:
        logging.info("Server stopped by user")
    except Exception:
        logging.critical("Server error", exc_info=True)
