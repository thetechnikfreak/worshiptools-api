import html
import json
import logging
import os
import platform
import queue
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import websocket

logger = logging.getLogger(__name__)

SLIDE_TYPE_MAP: Dict[str, str] = {
    "text": "song",
    "slides": "presentation",
    "presentation": "presentation",
    "googleSlides": "presentation",
    "bible": "bible",
    "media": "media",
    "web": "web",
    "webVid": "web_video",
    "liveVid": "live_video",
    "sslvid": "lyric_video",
    "color": "color",
    "inherit": "blank",
    "": "blank",
}

CHUNK_TTL_SECONDS = 60.0
PRESENTATION_SOURCE_TTL_SECONDS = 300.0
ALLOWED_COMMANDS = frozenset({
    "activate",
    "next",
    "previous",
    "fireCue",
    "fireSlide",
    "clearScreen",
    "alert",
    "stageAlert",
    "media",
})


def _clean_slide_notes(raw_notes: Any) -> Optional[str]:
    """Strip inline <style> blocks and HTML tags from Presenter slide notes."""
    if not isinstance(raw_notes, str) or not raw_notes.strip():
        return None
    cleaned = re.sub(r"<style\b[^>]*>.*?</style>", "", raw_notes, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or None


def parse_slide_identifier(slide_ref_id: str, cue_id: str = "") -> Dict[str, Any]:
    """
    Parse Presenter's composite slide ID `"{cue_id}-{slide_id}-slide-{N}"`.
    Handles UUID hyphens in both `cue_id` and `slide_id`.
    """
    result: Dict[str, Any] = {
        "id": slide_ref_id,
        "slide_id": None,
        "number": None,
    }
    if not slide_ref_id:
        return result

    remainder = slide_ref_id
    prefix = f"{cue_id}-" if cue_id else ""
    if prefix and remainder.startswith(prefix):
        remainder = remainder[len(prefix):]

    if "-slide-" in remainder:
        slide_id_part, num_part = remainder.rsplit("-slide-", 1)
        result["slide_id"] = slide_id_part or None
        if num_part.isdigit():
            result["number"] = int(num_part)
    else:
        result["slide_id"] = remainder or None

    return result


def classify_client_event(
    client_event: Optional[Dict[str, Any]],
    slides_event: Optional[Dict[str, Any]] = None,
    presentation_source: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Normalize a Presenter `client-event` payload (optionally enriched with
    `client-slides` and the Firestore `slides` document's `external.source`).
    """
    ev = client_event if isinstance(client_event, dict) else {}
    raw_cue = ev.get("current_cue") if isinstance(ev.get("current_cue"), dict) else None
    fg = raw_cue.get("foreground") if raw_cue and isinstance(raw_cue.get("foreground"), dict) else {}
    bg = raw_cue.get("background") if raw_cue and isinstance(raw_cue.get("background"), dict) else {}

    fg_type = str(fg.get("type") or "")
    bg_type = str(bg.get("type") or "")
    raw_type = fg_type or bg_type or ""
    slide_type = SLIDE_TYPE_MAP.get(raw_type, raw_type or "blank")
    if fg_type == "googleSlides" and presentation_source is None:
        presentation_source = "google_slides"

    raw_slide = ev.get("current_slide") if isinstance(ev.get("current_slide"), dict) else None
    slide_ref_id = str(raw_slide.get("id") or "") if raw_slide else ""
    is_live = bool(slide_ref_id)

    cue_id = str(raw_cue.get("id") or "") if raw_cue else ""
    current_cue: Optional[Dict[str, Any]] = None
    if raw_cue:
        bg_data = bg.get("data") if isinstance(bg.get("data"), dict) else {}
        current_cue = {
            "id": cue_id,
            "name": raw_cue.get("name"),
            "song_id": fg.get("text") if fg_type == "text" else None,
            "presentation_id": fg.get("presentation") if fg_type in ("slides", "presentation", "googleSlides") else None,
            "media_id": bg.get("media") if bg_type == "media" else None,
            "web_url": bg_data.get("url") if bg_type == "web" else None,
        }

    current_slide: Optional[Dict[str, Any]] = None
    if slide_ref_id:
        parsed = parse_slide_identifier(slide_ref_id, cue_id=cue_id)
        current_slide = {
            "id": parsed["id"],
            "slide_id": parsed["slide_id"],
            "number": parsed["number"],
            "total": None,
            "title": None,
            "content": None,
            "notes": None,
            "song_key": None,
        }
        if isinstance(slides_event, dict) and str(slides_event.get("cue") or "") == cue_id:
            slides_list = slides_event.get("slides")
            if isinstance(slides_list, list):
                current_slide["total"] = len(slides_list)
                matched_slide = None
                for entry in slides_list:
                    if isinstance(entry, dict) and str(entry.get("id") or "") == slide_ref_id:
                        matched_slide = entry
                        break
                if matched_slide is None and parsed["number"] is not None:
                    idx = parsed["number"] - 1
                    if 0 <= idx < len(slides_list) and isinstance(slides_list[idx], dict):
                        matched_slide = slides_list[idx]
                if matched_slide is not None:
                    current_slide["title"] = matched_slide.get("title")
                    current_slide["content"] = matched_slide.get("content")
                    current_slide["notes"] = _clean_slide_notes(matched_slide.get("notes"))
                    current_slide["song_key"] = matched_slide.get("songKey")

    raw_cuelist = ev.get("cuelist") if isinstance(ev.get("cuelist"), dict) else None
    cuelist = {"id": raw_cuelist.get("id"), "name": raw_cuelist.get("name")} if raw_cuelist else None

    raw_next = ev.get("next_cue") if isinstance(ev.get("next_cue"), dict) else None
    next_cue = {"id": raw_next.get("id"), "name": raw_next.get("name")} if raw_next else None

    raw_prev = ev.get("prev_cue") if isinstance(ev.get("prev_cue"), dict) else None
    prev_cue = {"id": raw_prev.get("id"), "name": raw_prev.get("name")} if raw_prev else None

    return {
        "is_live": is_live,
        "slide_type": slide_type,
        "raw_type": raw_type,
        "foreground_type": fg_type,
        "background_type": bg_type,
        "presentation_source": presentation_source,
        "cuelist": cuelist,
        "current_cue": current_cue,
        "current_slide": current_slide,
        "next_cue": next_cue,
        "prev_cue": prev_cue,
        "alerts": {
            "display": ev.get("alert") or None,
            "stage": ev.get("stageAlert") or None,
        },
        "countdown": ev.get("countdown") or None,
        "preview": ev.get("preview"),
        "presenter_version": ev.get("presenterVersion") or None,
    }


class ChunkAssembler:
    """
    Reassembles Presenter's chunked Pusher events (`{id, i, total, chunk}`)
    while passing through already-complete (unchunked) payloads unchanged.
    """

    def __init__(self, ttl_seconds: float = CHUNK_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._buffers: Dict[Tuple[str, str, str], Tuple[float, int, Dict[int, str]]] = {}

    def _evict_expired(self, now: float) -> None:
        expired = [k for k, (ts, _, _) in self._buffers.items() if now - ts > self.ttl_seconds]
        for k in expired:
            self._buffers.pop(k, None)

    def feed(self, channel: str, event_name: str, payload: Any) -> Optional[Any]:
        now = time.monotonic()
        self._evict_expired(now)

        if not isinstance(payload, dict) or not {"id", "i", "total", "chunk"}.issubset(payload.keys()):
            return payload

        chunk_id = str(payload["id"])
        idx = int(payload["i"])
        total = int(payload["total"])
        chunk = str(payload["chunk"])
        if total <= 0 or idx < 0 or idx >= total:
            return None

        key = (channel, event_name, chunk_id)
        if key not in self._buffers:
            self._buffers[key] = (now, total, {})
        ts, stored_total, parts = self._buffers[key]
        if stored_total != total:
            parts = {}
            stored_total = total
        parts[idx] = chunk
        self._buffers[key] = (ts, stored_total, parts)

        if len(parts) < stored_total:
            return None

        self._buffers.pop(key, None)
        joined = "".join(parts[i] for i in range(stored_total))
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            logger.warning("Failed to parse reassembled chunk payload for %s on %s", event_name, channel)
            return None


def _parse_pusher_data(raw_data: Any) -> Any:
    if isinstance(raw_data, str):
        try:
            return json.loads(raw_data)
        except json.JSONDecodeError:
            return raw_data
    return raw_data


def _get_machine_os() -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "WIN"
    if sys_name == "darwin":
        return "MAC"
    return "LINUX"


class PresenterLiveMonitor:
    """
    Listens to WorshipTools Presenter desktop instances over Pusher WebSockets
    (protocol v7) and exposes the current live cue/slide state.
    """

    def __init__(
        self,
        wt_api: Any,
        listener_name: Optional[str] = None,
        target_machine_id: Optional[str] = None,
        ws_factory: Optional[Callable[..., Any]] = None,
    ):
        self.wt = wt_api
        self.listener_name = listener_name or os.environ.get("WORSHIPTOOLS_LISTENER_NAME") or "worshiptools-api"
        self.target_machine_id = target_machine_id
        self._ws_factory = ws_factory or websocket.WebSocketApp

        self.listener_machine_id = (
            os.environ.get("WORSHIPTOOLS_LISTENER_ID")
            or str(uuid.uuid5(uuid.NAMESPACE_DNS, f"worshiptools-live-listener.{wt_api.account_id}"))
        )

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._connected_event = threading.Event()
        self._state_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ws: Optional[Any] = None
        self._socket_id: Optional[str] = None

        self._pusher_state: str = "disconnected"
        self._last_error: Optional[str] = None
        self._connected_in_run: bool = False
        self._machines: Dict[str, Dict[str, Any]] = {}
        self._machine_states: Dict[str, Dict[str, Any]] = {}
        self._subscribed_channels: set[str] = set()
        self._activated_machines: set[str] = set()
        self._presentation_source_cache: Dict[str, Tuple[float, Optional[str]]] = {}
        self._assembler = ChunkAssembler()
        self._subscribers: set[queue.Queue] = set()

    def subscribe_updates(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe_updates(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _notify_subscribers(self) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(True)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(True)
                except queue.Full:
                    pass

    def ensure_started(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="presenter-live-monitor", daemon=True)
            self._thread.start()

    def wait_until_connected(self, timeout: float = 2.0) -> bool:
        return self._connected_event.wait(timeout=timeout)

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            ws = self._ws
            self._pusher_state = "disconnected"
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=3.0)

    def _account_channel(self) -> str:
        return f"presence-{self.wt.account_id}"

    def _machine_presence_channel(self, machine_id: str) -> str:
        return f"presence-{self.wt.account_id}.{machine_id}"

    def _machine_private_channel(self, machine_id: str) -> str:
        return f"private-{self.wt.account_id}.{machine_id}"

    def _machine_id_from_channel(self, channel: str) -> Optional[str]:
        for prefix in (f"presence-{self.wt.account_id}.", f"private-{self.wt.account_id}."):
            if channel.startswith(prefix):
                return channel[len(prefix):]
        return None

    def _authorize_channel(self, socket_id: str, channel_name: str) -> Dict[str, Any]:
        payload = {
            "socket_id": socket_id,
            "channel_name": channel_name,
            "machineId": self.listener_machine_id,
            # Must be JSON boolean False; the backend coerces non-empty strings like "false" to True.
            "discoverable": False,
            "machineOS": _get_machine_os(),
            "machineArch": platform.machine() or "x64",
            "machineName": self.listener_name,
            # The backend maps POST "client" to user_info.clientVersion and derives user_info.client
            # from the wePresenterStageDisplayBrowser JWT aud claim (never counted against maxSessions).
            "client": "1.0.0",
            "events": "event,slides,cuelist",
        }
        resp = self.wt.authorize_pusher_channel(payload)
        return resp if isinstance(resp, dict) else {}

    def _send_ws(self, event_name: str, data: Any, channel: Optional[str] = None) -> bool:
        with self._lock:
            ws = self._ws
        if ws is None:
            return False
        frame: Dict[str, Any] = {"event": event_name, "data": data}
        if channel:
            frame["channel"] = channel
        try:
            ws.send(json.dumps(frame))
            return True
        except Exception as e:
            logger.warning("Failed sending Pusher event %s on %s: %s", event_name, channel, e)
            return False

    def _subscribe_channel(self, channel_name: str) -> None:
        with self._lock:
            socket_id = self._socket_id
        if not socket_id:
            return
        try:
            auth_resp = self._authorize_channel(socket_id, channel_name)
        except Exception as e:
            logger.warning("Failed to authorize Pusher channel %s: %s", channel_name, e)
            with self._lock:
                self._last_error = str(e)
            return

        sub_data: Dict[str, Any] = {"channel": channel_name}
        if "auth" in auth_resp:
            sub_data["auth"] = auth_resp["auth"]
        if "channel_data" in auth_resp:
            sub_data["channel_data"] = auth_resp["channel_data"]
        self._send_ws("pusher:subscribe", sub_data)

    def _unsubscribe_channel(self, channel_name: str) -> None:
        with self._lock:
            self._subscribed_channels.discard(channel_name)
        self._send_ws("pusher:unsubscribe", {"channel": channel_name})

    def _is_presenter_desktop(self, member_id: str, info: Optional[Dict[str, Any]]) -> bool:
        if not member_id or member_id == self.listener_machine_id:
            return False
        if self.target_machine_id and member_id != self.target_machine_id:
            return False
        if not isinstance(info, dict):
            return False
        client = str(info.get("client") or "")
        raw_disc = info.get("discoverable")
        discoverable = raw_disc is True or str(raw_disc or "").lower() == "true"
        return client == "weDesktop" or (not client and discoverable)

    def _register_machine(self, machine_id: str, info: Dict[str, Any]) -> None:
        if not self._is_presenter_desktop(machine_id, info):
            return
        should_subscribe = False
        with self._lock:
            already_present = machine_id in self._machines
            self._machines[machine_id] = {
                "id": machine_id,
                "name": info.get("machineName") or info.get("name") or machine_id,
                "os": info.get("machineOS"),
                "arch": info.get("machineArch"),
                "client": info.get("client"),
                "connected_at": datetime.now(timezone.utc).isoformat(),
            }
            if not already_present:
                should_subscribe = True
        if should_subscribe:
            self._subscribe_channel(self._machine_presence_channel(machine_id))
            self._subscribe_channel(self._machine_private_channel(machine_id))
        self._notify_subscribers()

    def _remove_machine(self, machine_id: str) -> None:
        with self._lock:
            existed = self._machines.pop(machine_id, None) is not None
            self._activated_machines.discard(machine_id)
            self._subscribed_channels.discard(self._machine_presence_channel(machine_id))
            self._subscribed_channels.discard(self._machine_private_channel(machine_id))
        if existed:
            self._unsubscribe_channel(self._machine_presence_channel(machine_id))
            self._unsubscribe_channel(self._machine_private_channel(machine_id))
            self._notify_subscribers()

    def _maybe_activate_machine(self, machine_id: str) -> None:
        pres_ch = self._machine_presence_channel(machine_id)
        priv_ch = self._machine_private_channel(machine_id)
        should_activate = False
        with self._lock:
            if (
                pres_ch in self._subscribed_channels
                and priv_ch in self._subscribed_channels
                and machine_id not in self._activated_machines
            ):
                self._activated_machines.add(machine_id)
                should_activate = True
        if should_activate:
            self._send_ws("client-command", {"action": "activate"}, channel=priv_ch)

    def _handle_message(self, raw_message: str) -> None:
        try:
            msg = json.loads(raw_message)
        except (TypeError, json.JSONDecodeError):
            logger.debug("Ignoring non-JSON Pusher message")
            return

        event_name = msg.get("event") or ""
        channel = msg.get("channel") or ""
        data = _parse_pusher_data(msg.get("data"))

        if event_name == "pusher:connection_established":
            socket_id = data.get("socket_id") if isinstance(data, dict) else None
            with self._lock:
                self._socket_id = socket_id
                self._pusher_state = "connected"
                self._last_error = None
                self._connected_in_run = True
                self._subscribed_channels.clear()
                self._activated_machines.clear()
                self._machines.clear()
            self._connected_event.set()
            self._notify_subscribers()
            if socket_id:
                self._subscribe_channel(self._account_channel())
            return

        if event_name == "pusher:ping":
            self._send_ws("pusher:pong", {})
            return

        if event_name == "pusher:error":
            err_msg = data.get("message") if isinstance(data, dict) else str(data)
            with self._lock:
                self._last_error = str(err_msg)
            logger.warning("Pusher error event: %s", err_msg)
            self._notify_subscribers()
            return

        if event_name == "pusher_internal:subscription_succeeded":
            with self._lock:
                self._subscribed_channels.add(channel)
            if channel == self._account_channel() and isinstance(data, dict):
                presence = data.get("presence") if isinstance(data.get("presence"), dict) else {}
                members_hash = presence.get("hash") if isinstance(presence.get("hash"), dict) else {}
                for member_id, info in members_hash.items():
                    self._register_machine(str(member_id), info if isinstance(info, dict) else {})
            else:
                machine_id = self._machine_id_from_channel(channel)
                if machine_id:
                    self._maybe_activate_machine(machine_id)
            return

        if event_name == "pusher_internal:member_added" and channel == self._account_channel():
            if isinstance(data, dict):
                member_id = str(data.get("user_id") or "")
                info = data.get("user_info") if isinstance(data.get("user_info"), dict) else {}
                self._register_machine(member_id, info)
            return

        if event_name == "pusher_internal:member_removed" and channel == self._account_channel():
            if isinstance(data, dict):
                member_id = str(data.get("user_id") or "")
                if member_id:
                    self._remove_machine(member_id)
            return

        if event_name in ("client-event", "client-slides", "client-cuelist"):
            machine_id = self._machine_id_from_channel(channel)
            if not machine_id:
                return
            assembled = self._assembler.feed(channel, event_name, data)
            if assembled is None:
                return
            now_iso = datetime.now(timezone.utc).isoformat()
            with self._lock:
                entry = self._machine_states.setdefault(
                    machine_id,
                    {"client_event": None, "slides_event": None, "cuelist_event": None, "updated_at": None},
                )
                if event_name == "client-event":
                    entry["client_event"] = assembled
                    entry["updated_at"] = now_iso
                elif event_name == "client-slides":
                    entry["slides_event"] = assembled
                    entry["updated_at"] = entry["updated_at"] or now_iso
                elif event_name == "client-cuelist":
                    entry["cuelist_event"] = assembled
                    entry["updated_at"] = entry["updated_at"] or now_iso
            if event_name == "client-event":
                self._state_event.set()
            self._notify_subscribers()

    def _run_loop(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            wait_seconds = backoff
            try:
                with self._lock:
                    self._pusher_state = "connecting"
                    self._connected_in_run = False
                cfg = self.wt.get_pusher_config()
                if not isinstance(cfg, dict) or not cfg.get("APP_KEY") or not cfg.get("CLUSTER"):
                    raise ValueError("Invalid Pusher config returned by /v1/account/{id}/pusher")

                app_key = cfg["APP_KEY"]
                cluster = cfg["CLUSTER"]
                ws_url = f"wss://ws-{cluster}.pusher.com/app/{app_key}?protocol=7&client=js&version=8.4.0&flash=false"

                def on_message(_ws, message):
                    self._handle_message(message)

                def on_error(_ws, error):
                    with self._lock:
                        self._pusher_state = "error"
                        self._last_error = str(error)
                    logger.warning("Pusher WebSocket error: %s", error)
                    self._notify_subscribers()

                def on_close(_ws, _status_code, _close_msg):
                    self._connected_event.clear()
                    with self._lock:
                        if not self._stop_event.is_set():
                            self._pusher_state = "disconnected"
                        self._ws = None
                        self._socket_id = None
                        self._subscribed_channels.clear()
                        self._activated_machines.clear()
                    self._notify_subscribers()

                ws_app = self._ws_factory(
                    ws_url,
                    on_message=on_message,
                    on_error=on_error,
                    on_close=on_close,
                )
                with self._lock:
                    self._ws = ws_app

                ws_app.run_forever(ping_interval=30, ping_timeout=10)
                with self._lock:
                    established = self._connected_in_run
                if established:
                    backoff = 2.0
                    wait_seconds = backoff
                else:
                    wait_seconds = backoff
                    backoff = min(backoff * 2.0, 30.0)
            except Exception as e:
                self._connected_event.clear()
                resp = getattr(e, "response", None)
                status_code = getattr(resp, "status_code", None)
                err_text = str(e)
                if resp is not None:
                    detail = (getattr(resp, "text", None) or "").strip()[:300]
                    if detail and detail not in err_text:
                        err_text = f"{err_text} | body={detail}"
                with self._lock:
                    self._pusher_state = "error"
                    self._last_error = err_text
                    self._ws = None
                logger.warning("Pusher live monitor connection failed: %s", err_text)
                self._notify_subscribers()
                if status_code in (401, 403):
                    wait_seconds = max(backoff, 30.0)
                    backoff = min(wait_seconds * 2.0, 300.0)
                else:
                    wait_seconds = backoff
                    backoff = min(backoff * 2.0, 30.0)

            if self._stop_event.is_set():
                break
            self._stop_event.wait(timeout=wait_seconds)

    def request_refresh(self, machine_id: Optional[str] = None, timeout: float = 1.5) -> bool:
        with self._lock:
            if machine_id:
                targets = [machine_id] if machine_id in self._machines else []
            else:
                targets = list(self._machines.keys())

        if not targets:
            return False

        self._state_event.clear()
        sent = False
        for mid in targets:
            sent = self._send_ws(
                "client-command",
                {"action": "activate"},
                channel=self._machine_private_channel(mid),
            ) or sent

        if not sent:
            return False
        return self._state_event.wait(timeout=timeout)

    def send_command(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        machine_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send a validated remote-control client-command to Presenter over Pusher."""
        if not isinstance(action, str) or action not in ALLOWED_COMMANDS:
            raise ValueError(f"Unsupported or disallowed action: {action}")

        p = params if isinstance(params, dict) else {}

        with self._lock:
            target_id = self._select_machine_id(machine_id)
            if not target_id:
                raise RuntimeError("No Presenter desktop machine is currently online.")
            st_copy = dict(self._machine_states.get(target_id) or {})

        if action in ("activate", "next", "previous"):
            payload: Dict[str, Any] = {"action": action}
        elif action == "clearScreen":
            payload = {"action": "clearScreen"}
            layer = p.get("layer")
            if layer == "foreground":
                payload["keepBackground"] = True
            elif layer == "background":
                payload["keepForeground"] = True
            elif layer in (None, "", "all"):
                if "keepBackground" in p:
                    payload["keepBackground"] = bool(p["keepBackground"])
                if "keepForeground" in p:
                    payload["keepForeground"] = bool(p["keepForeground"])
            else:
                raise ValueError(f"Unsupported clearScreen layer: {layer}")
        elif action == "fireCue":
            cue_id = p.get("id")
            if not cue_id and p.get("index") is not None:
                try:
                    idx = int(p["index"]) - 1
                except (TypeError, ValueError):
                    raise ValueError("Invalid cue index.")
                cuelist_event = st_copy.get("cuelist_event")
                if isinstance(cuelist_event, list) and 0 <= idx < len(cuelist_event):
                    entry = cuelist_event[idx]
                    if isinstance(entry, dict):
                        cue_id = entry.get("id")
            if not cue_id:
                raise ValueError("fireCue requires a valid 'id' or resolvable 1-based 'index'.")
            payload = {"action": "fireCue", "id": str(cue_id)}
        elif action == "fireSlide":
            slide_id = p.get("id")
            if not slide_id and p.get("number") is not None:
                try:
                    idx = int(p["number"]) - 1
                except (TypeError, ValueError):
                    raise ValueError("Invalid slide number.")
                slides_event = st_copy.get("slides_event")
                slides_list = slides_event.get("slides") if isinstance(slides_event, dict) else None
                if isinstance(slides_list, list) and 0 <= idx < len(slides_list):
                    entry = slides_list[idx]
                    if isinstance(entry, dict):
                        slide_id = entry.get("id")
            if not slide_id:
                raise ValueError("fireSlide requires a valid 'id' or resolvable 1-based 'number'.")
            payload = {"action": "fireSlide", "id": str(slide_id)}
        elif action in ("alert", "stageAlert"):
            payload = {"action": action, "value": str(p.get("value", ""))}
        elif action == "media":
            payload = {**p, "action": "media"}
        else:
            raise ValueError(f"Unsupported or disallowed action: {action}")

        ok = self._send_ws(
            "client-command",
            payload,
            channel=self._machine_private_channel(target_id),
        )
        if not ok:
            raise RuntimeError("Failed to send command over Pusher WebSocket.")
        return {"machine_id": target_id, "command": payload}

    def _resolve_presentation_source(self, presentation_id: Optional[str]) -> Optional[str]:
        if not presentation_id:
            return None
        now = time.monotonic()
        with self._lock:
            cached = self._presentation_source_cache.get(presentation_id)
            if cached and now - cached[0] < PRESENTATION_SOURCE_TTL_SECONDS:
                return cached[1]
        source: Optional[str] = None
        try:
            doc = self.wt.get_firestore_document(f"slides/{presentation_id}")
            ext_fields = (
                doc.get("fields", {})
                .get("data", {})
                .get("mapValue", {})
                .get("fields", {})
                .get("external", {})
                .get("mapValue", {})
                .get("fields", {})
            )
            src_val = ext_fields.get("source", {}).get("stringValue")
            source = str(src_val) if src_val else "native"
        except Exception as e:
            logger.debug("Could not resolve presentation source for %s: %s", presentation_id, e)
            return None
        with self._lock:
            self._presentation_source_cache[presentation_id] = (now, source)
        return source

    def _select_machine_id(self, requested_id: Optional[str]) -> Optional[str]:
        if requested_id:
            return requested_id if requested_id in self._machines else None
        if not self._machines:
            return None
        best_id: Optional[str] = None
        best_ts = ""
        for mid in self._machines:
            st = self._machine_states.get(mid)
            ts = (st or {}).get("updated_at") or ""
            if ts > best_ts:
                best_ts = ts
                best_id = mid
        return best_id or next(iter(self._machines))

    def get_state(
        self,
        machine_id: Optional[str] = None,
        include_raw: bool = False,
        refresh: bool = False,
    ) -> Dict[str, Any]:
        if refresh:
            self.request_refresh(machine_id=machine_id)

        with self._lock:
            pusher_state = self._pusher_state
            last_error = self._last_error
            machines_list = list(self._machines.values())
            selected_id = self._select_machine_id(machine_id)
            machine_info = dict(self._machines[selected_id]) if selected_id and selected_id in self._machines else None
            st_copy = dict(self._machine_states.get(selected_id) or {}) if selected_id else {}

        connected = pusher_state == "connected"
        if not machine_info:
            return {
                "connected": connected,
                "pusher_state": pusher_state,
                "presenter_online": False,
                "machine_count": len(machines_list),
                "active_machine": None,
                "is_live": False,
                "slide_type": "offline",
                "raw_type": "",
                "foreground_type": "",
                "background_type": "",
                "presentation_source": None,
                "cuelist": None,
                "current_cue": None,
                "current_slide": None,
                "next_cue": None,
                "prev_cue": None,
                "alerts": {"display": None, "stage": None},
                "countdown": None,
                "preview": None,
                "presenter_version": None,
                "cuelist_items": [],
                "current_cue_slides": [],
                "updated_at": None,
                "machines": machines_list,
                "last_error": last_error,
            }

        client_event = st_copy.get("client_event")
        slides_event = st_copy.get("slides_event")
        cuelist_event = st_copy.get("cuelist_event")

        cuelist_items: List[Dict[str, Any]] = []
        if isinstance(cuelist_event, list):
            for entry in cuelist_event:
                if isinstance(entry, dict):
                    cuelist_items.append({
                        "id": entry.get("id"),
                        "name": entry.get("name"),
                        "type": entry.get("type"),
                    })

        current_cue_slides: List[Dict[str, Any]] = []
        raw_cue_id = ""
        if isinstance(client_event, dict) and isinstance(client_event.get("current_cue"), dict):
            raw_cue_id = str(client_event["current_cue"].get("id") or "")
        if isinstance(slides_event, dict) and str(slides_event.get("cue") or "") == raw_cue_id:
            slides_list = slides_event.get("slides")
            if isinstance(slides_list, list):
                for idx, entry in enumerate(slides_list):
                    if isinstance(entry, dict):
                        current_cue_slides.append({
                            "id": entry.get("id"),
                            "title": entry.get("title"),
                            "number": idx + 1,
                        })

        presentation_source = None
        if isinstance(client_event, dict):
            raw_cue = client_event.get("current_cue") if isinstance(client_event.get("current_cue"), dict) else {}
            fg = raw_cue.get("foreground") if isinstance(raw_cue.get("foreground"), dict) else {}
            if fg.get("type") == "slides" and fg.get("presentation"):
                presentation_source = self._resolve_presentation_source(str(fg["presentation"]))

        normalized = classify_client_event(
            client_event,
            slides_event=slides_event,
            presentation_source=presentation_source,
        )
        result: Dict[str, Any] = {
            "connected": connected,
            "pusher_state": pusher_state,
            "presenter_online": True,
            "machine_count": len(machines_list),
            "active_machine": machine_info,
            **normalized,
            "cuelist_items": cuelist_items,
            "current_cue_slides": current_cue_slides,
            "updated_at": st_copy.get("updated_at"),
            "machines": machines_list,
            "last_error": last_error,
        }
        if include_raw:
            result["raw"] = {
                "client_event": client_event,
                "slides": slides_event,
                "cuelist": cuelist_event,
            }
        return result
