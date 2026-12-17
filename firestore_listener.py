import json
import logging
import random
import re
import string
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests

logger = logging.getLogger(__name__)

FIRESTORE_DATABASE = "projects/worship-extreme-datastore/databases/(default)"
FIRESTORE_LISTEN_URL = "https://firestore.googleapis.com/google.firestore.v1.Firestore/Listen/channel"
SESSION_MAX_AGE_SECONDS = 45 * 60
TOKEN_REFRESH_LEEWAY_SECONDS = 5 * 60


class WebChannelFrameParser:
    """
    Incrementally parses Google WebChannel length-prefixed JSON frames:
        <length>\\n<json-array>
    Handles arbitrary chunk boundaries, UTF-8 characters (e.g. umlauts),
    and astral Unicode code points whose UTF-16 length differs from Python len().
    """

    def __init__(self) -> None:
        self._buf = ""
        self.last_aid = 0
        self._decoder = json.JSONDecoder()

    def reset(self) -> None:
        self._buf = ""
        self.last_aid = 0

    def feed(self, chunk: str) -> List[Tuple[int, Any]]:
        if not chunk:
            return []
        self._buf += chunk
        frames: List[Tuple[int, Any]] = []

        while True:
            buf_l = self._buf.lstrip("\r\n")
            if buf_l != self._buf:
                self._buf = buf_l
            nl = self._buf.find("\n")
            if nl == -1:
                break
            len_str = self._buf[:nl].strip()
            if not len_str.isdigit():
                break
            flen = int(len_str)
            rest = self._buf[nl + 1:]

            if len(rest) < flen:
                if len(rest.encode("utf-16-le")) // 2 < flen:
                    break
                try:
                    parsed, consumed = self._decoder.raw_decode(rest)
                except json.JSONDecodeError:
                    break
            else:
                try:
                    parsed = json.loads(rest[:flen])
                    consumed = flen
                except json.JSONDecodeError:
                    try:
                        parsed, consumed = self._decoder.raw_decode(rest)
                    except json.JSONDecodeError:
                        break

            self._buf = rest[consumed:]
            if not isinstance(parsed, list):
                continue
            for entry in parsed:
                if not isinstance(entry, list) or len(entry) < 2:
                    continue
                aid, items = entry[0], entry[1]
                if isinstance(aid, int) and aid > self.last_aid:
                    self.last_aid = aid
                frames.append((aid if isinstance(aid, int) else 0, items))

        return frames


def _parse_doc_path(doc_name: str, account_id: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract (collection, doc_id) from a Firestore document resource name."""
    if not doc_name:
        return None, None
    marker = f"/documents/accounts/{account_id}/"
    idx = doc_name.find(marker)
    if idx == -1:
        return None, None
    parts = doc_name[idx + len(marker):].split("/")
    if len(parts) >= 2:
        return parts[0], parts[1]
    return None, None


class FirestoreSyncListener:
    """
    Maintains a persistent Google Cloud Firestore Listen/channel (WebChannel v8)
    stream against WorshipTools collections (default: cuelists, songs) and triggers
    a debounced sync callback whenever an external change occurs.
    """

    def __init__(
        self,
        wt_api: Any,
        on_change: Callable[[Dict[str, Any]], None],
        collections: Sequence[str] = ("cuelists", "songs"),
        debounce_seconds: float = 4.0,
        is_sync_running: Optional[Callable[[], bool]] = None,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.wt = wt_api
        self.on_change = on_change
        self.collections = tuple(collections)
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.is_sync_running = is_sync_running
        self._session = session or requests.Session()

        self._target_to_collection: Dict[int, str] = {
            (idx + 1) * 2: col for idx, col in enumerate(self.collections)
        }
        self._collection_to_target: Dict[str, int] = {
            col: tid for tid, col in self._target_to_collection.items()
        }

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active_response: Optional[requests.Response] = None
        self._debounce_timer: Optional[threading.Timer] = None

        self._state = "stopped"
        self._connected = False
        self._last_error: Optional[str] = None
        self._own_client_id: Optional[str] = None

        self._resume_tokens: Dict[int, str] = {}
        self._current_targets: set[int] = set()
        self._ever_reached_current: set[int] = set()

        self._pending_collections: set[str] = set()
        self._pending_docs: List[str] = []
        self._changes_detected = 0
        self._self_writes_ignored = 0
        self._syncs_triggered = 0
        self._last_change_at: Optional[str] = None
        self._last_change_collection: Optional[str] = None
        self._last_change_doc: Optional[str] = None

    def ensure_started(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._state = "connecting"
            self._thread = threading.Thread(
                target=self._run_loop,
                name="firestore-sync-listener",
                daemon=True,
            )
            self._thread.start()

    def wait_until_ready(self, timeout: float = 10.0) -> bool:
        return self._ready_event.wait(timeout=timeout)

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._connected = False
            self._state = "stopped"
            timer = self._debounce_timer
            self._debounce_timer = None
            resp = self._active_response
            self._active_response = None
        if timer is not None:
            timer.cancel()
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=3.0)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            ready_cols = sorted(
                self._target_to_collection[tid]
                for tid in self._current_targets
                if tid in self._target_to_collection
            )
            return {
                "enabled": self._state != "stopped",
                "connected": self._connected,
                "state": self._state,
                "collections": list(self.collections),
                "ready_collections": ready_cols,
                "changes_detected": self._changes_detected,
                "self_writes_ignored": self._self_writes_ignored,
                "syncs_triggered": self._syncs_triggered,
                "last_change_at": self._last_change_at,
                "last_change_collection": self._last_change_collection,
                "last_change_doc": self._last_change_doc,
                "last_error": self._last_error,
            }

    def _get_own_client_id(self) -> Optional[str]:
        if self._own_client_id is not None:
            return self._own_client_id
        try:
            meta = self.wt.get_write_metadata()
            cid = meta.get("client", {}).get("id") if isinstance(meta, dict) else None
            if cid:
                self._own_client_id = str(cid)
        except Exception as e:
            logger.debug("Could not fetch own client id for echo filtering: %s", e)
        return self._own_client_id

    @staticmethod
    def _random_zx() -> str:
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=12))

    def _build_add_target_payload(self, tid: int, col: str, resume_token: Optional[str]) -> Dict[str, Any]:
        add_target: Dict[str, Any] = {
            "query": {
                "parent": f"{FIRESTORE_DATABASE}/documents/accounts/{self.wt.account_id}",
                "structuredQuery": {
                    "from": [{"collectionId": col}],
                },
            },
            "targetId": tid,
        }
        if resume_token:
            add_target["resumeToken"] = resume_token
        return {"database": FIRESTORE_DATABASE, "addTarget": add_target}

    def _open_channel(self, fb_token: str) -> Tuple[str, str]:
        with self._lock:
            resume_snapshot = dict(self._resume_tokens)

        form: Dict[str, str] = {"count": str(len(self._target_to_collection)), "ofs": "0"}
        for idx, (tid, col) in enumerate(self._target_to_collection.items()):
            payload = self._build_add_target_payload(tid, col, resume_snapshot.get(tid))
            form[f"req{idx}___data__"] = json.dumps(payload)

        resp = self._session.post(
            FIRESTORE_LISTEN_URL,
            params={
                "VER": "8",
                "database": FIRESTORE_DATABASE,
                "RID": "1",
                "CVER": "22",
                "X-HTTP-Session-Id": "gsessionid",
                "zx": self._random_zx(),
                "t": "1",
            },
            headers={
                "Authorization": f"Bearer {fb_token}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=form,
            timeout=15,
        )
        resp.raise_for_status()
        match = re.search(r'\["c","([^"]+)"', resp.text)
        if not match:
            raise ValueError(f"Firestore Listen handshake missing SID (body={resp.text[:200]!r})")
        sid = match.group(1)
        gsessionid = resp.headers.get("X-HTTP-Session-Id", "")
        return sid, gsessionid

    def _handle_listen_event(self, ev: Dict[str, Any]) -> None:
        if "targetChange" in ev and isinstance(ev["targetChange"], dict):
            tc = ev["targetChange"]
            t_type = tc.get("targetChangeType")
            raw_ids = tc.get("targetIds") or []
            target_ids = [int(t) for t in raw_ids if isinstance(t, int)]
            resume_token = tc.get("resumeToken")
            cause = tc.get("cause")

            if t_type == "RESET":
                with self._lock:
                    reset_ids = target_ids if target_ids else list(self._target_to_collection.keys())
                    for tid in reset_ids:
                        self._resume_tokens.pop(tid, None)
                        self._current_targets.discard(tid)
                        self._ever_reached_current.discard(tid)
                    if not self._target_to_collection.keys() <= self._current_targets:
                        self._ready_event.clear()
                return

            if t_type == "REMOVE":
                with self._lock:
                    rem_ids = target_ids if target_ids else list(self._target_to_collection.keys())
                    for tid in rem_ids:
                        self._resume_tokens.pop(tid, None)
                        self._current_targets.discard(tid)
                        self._ever_reached_current.discard(tid)
                    self._ready_event.clear()
                if cause:
                    raise RuntimeError(f"Firestore listen target removed: {cause}")
                return

            if t_type == "CURRENT":
                all_ready = False
                with self._lock:
                    cur_ids = target_ids if target_ids else list(self._target_to_collection.keys())
                    for tid in cur_ids:
                        if tid in self._target_to_collection:
                            self._current_targets.add(tid)
                            self._ever_reached_current.add(tid)
                    if resume_token:
                        for tid in cur_ids:
                            if tid in self._target_to_collection:
                                self._resume_tokens[tid] = str(resume_token)
                    all_ready = set(self._target_to_collection.keys()) <= self._current_targets
                    if all_ready:
                        self._state = "listening"
                        self._connected = True
                        self._last_error = None
                if all_ready:
                    self._ready_event.set()
                return

            if resume_token:
                with self._lock:
                    tok_ids = target_ids if target_ids else list(self._current_targets)
                    for tid in tok_ids:
                        if tid in self._target_to_collection:
                            self._resume_tokens[tid] = str(resume_token)
            return

        if "documentChange" in ev and isinstance(ev["documentChange"], dict):
            dc = ev["documentChange"]
            doc = dc.get("document") if isinstance(dc.get("document"), dict) else {}
            doc_name = str(doc.get("name") or "")
            raw_tids = dc.get("targetIds") or []
            target_ids = [int(t) for t in raw_tids if isinstance(t, int)]
            col, doc_id = _parse_doc_path(doc_name, self.wt.account_id)
            if not target_ids and col in self._collection_to_target:
                target_ids = [self._collection_to_target[col]]
            if not col and target_ids:
                col = self._target_to_collection.get(target_ids[0])

            with self._lock:
                is_live = any(tid in self._ever_reached_current for tid in target_ids)
            if not is_live:
                return

            own_client_id = self._get_own_client_id()
            doc_client_id = (
                doc.get("fields", {})
                .get("client", {})
                .get("mapValue", {})
                .get("fields", {})
                .get("id", {})
                .get("stringValue")
            )
            if own_client_id and doc_client_id == own_client_id:
                with self._lock:
                    self._self_writes_ignored += 1
                logger.debug("Ignored self-originated Firestore write on %s/%s", col, doc_id)
                return

            self._record_change(col or "unknown", doc_id or doc_name)
            return

        for del_key in ("documentDelete", "documentRemove"):
            if del_key in ev and isinstance(ev[del_key], dict):
                dd = ev[del_key]
                doc_name = str(dd.get("document") or "")
                raw_tids = dd.get("removedTargetIds") or []
                target_ids = [int(t) for t in raw_tids if isinstance(t, int)]
                col, doc_id = _parse_doc_path(doc_name, self.wt.account_id)
                if not target_ids and col in self._collection_to_target:
                    target_ids = [self._collection_to_target[col]]
                if not col and target_ids:
                    col = self._target_to_collection.get(target_ids[0])

                with self._lock:
                    is_live = any(tid in self._ever_reached_current for tid in target_ids)
                if not is_live:
                    return

                self._record_change(col or "unknown", doc_id or doc_name)
                return

    def _record_change(self, collection: str, doc_id: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._changes_detected += 1
            self._last_change_at = now_iso
            self._last_change_collection = collection
            self._last_change_doc = doc_id
            self._pending_collections.add(collection)
            label = f"{collection}/{doc_id}"
            if label not in self._pending_docs and len(self._pending_docs) < 50:
                self._pending_docs.append(label)
        logger.info("Firestore change detected on %s/%s; scheduling debounced sync", collection, doc_id)
        self._schedule_debounced_trigger()

    def _schedule_debounced_trigger(self, delay_override: Optional[float] = None) -> None:
        delay = self.debounce_seconds if delay_override is None else max(0.0, float(delay_override))
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
            timer = threading.Timer(delay, self._fire_trigger)
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def _fire_trigger(self) -> None:
        if self._stop_event.is_set():
            return
        if self.is_sync_running and self.is_sync_running():
            retry_delay = max(self.debounce_seconds, 1.0)
            logger.debug("Sync already running; deferring Firestore trigger by %.1fs", retry_delay)
            self._schedule_debounced_trigger(delay_override=retry_delay)
            return

        with self._lock:
            self._debounce_timer = None
            if not self._pending_collections:
                return
            cols = sorted(self._pending_collections)
            docs = list(self._pending_docs)
            self._pending_collections.clear()
            self._pending_docs.clear()
            self._syncs_triggered += 1

        info = {
            "collections": cols,
            "documents": docs,
            "trigger": f"firestore:{','.join(cols)}",
        }
        try:
            self.on_change(info)
        except Exception as e:
            logger.error("Firestore-triggered sync failed: %s", e, exc_info=True)

    def _run_loop(self) -> None:
        backoff = 2.0
        force_refresh_token = False
        while not self._stop_event.is_set():
            wait_seconds = backoff
            try:
                with self._lock:
                    self._state = "connecting"
                    self._current_targets.clear()
                fb_token = self.wt.get_firebase_id_token(force_refresh=force_refresh_token)
                force_refresh_token = False
                sid, gsessionid = self._open_channel(fb_token)
                session_started_at = time.monotonic()
                parser = WebChannelFrameParser()
                with self._lock:
                    self._connected = True
                    self._state = "syncing"
                    self._last_error = None
                logger.info("Firestore real-time listener connected for collections: %s", ", ".join(self.collections))

                while not self._stop_event.is_set():
                    if self.wt._is_jwt_expired(fb_token, leeway_seconds=TOKEN_REFRESH_LEEWAY_SECONDS):
                        logger.debug("Refreshing Firebase token for Firestore listener")
                        force_refresh_token = True
                        break
                    if time.monotonic() - session_started_at > SESSION_MAX_AGE_SECONDS:
                        logger.debug("Rotating Firestore WebChannel session")
                        break

                    params = {
                        "VER": "8",
                        "database": FIRESTORE_DATABASE,
                        "RID": "rpc",
                        "SID": sid,
                        "CI": "0",
                        "AID": str(parser.last_aid),
                        "TYPE": "xmlhttp",
                        "gsessionid": gsessionid,
                        "t": "1",
                    }
                    try:
                        resp = self._session.get(
                            FIRESTORE_LISTEN_URL,
                            params=params,
                            headers={"Authorization": f"Bearer {fb_token}"},
                            stream=True,
                            timeout=(10, 75),
                        )
                    except requests.exceptions.ReadTimeout:
                        continue

                    with self._lock:
                        self._active_response = resp

                    try:
                        if resp.status_code in (401, 403):
                            resp.raise_for_status()
                        if resp.status_code in (400, 410):
                            logger.debug("Firestore WebChannel SID expired (%s); reconnecting", resp.status_code)
                            backoff = 2.0
                            break
                        resp.raise_for_status()

                        for chunk in resp.iter_content(chunk_size=None, decode_unicode=True):
                            if self._stop_event.is_set():
                                break
                            if not chunk:
                                continue
                            for _aid, items in parser.feed(chunk):
                                if items == ["close"]:
                                    raise ConnectionError("Firestore WebChannel server closed stream")
                                if isinstance(items, list):
                                    for ev in items:
                                        if isinstance(ev, dict):
                                            self._handle_listen_event(ev)
                    except requests.exceptions.ReadTimeout:
                        continue
                    finally:
                        with self._lock:
                            if self._active_response is resp:
                                self._active_response = None
                        try:
                            resp.close()
                        except Exception:
                            pass

                if self._stop_event.is_set():
                    break
                if time.monotonic() - session_started_at < 5.0:
                    wait_seconds = backoff
                    backoff = min(backoff * 2.0, 30.0)
                else:
                    backoff = 2.0
                    wait_seconds = 1.0
            except Exception as e:
                if self._stop_event.is_set():
                    break
                self._ready_event.clear()
                resp = getattr(e, "response", None)
                status_code = getattr(resp, "status_code", None)
                err_text = str(e)
                if resp is not None:
                    detail = (getattr(resp, "text", None) or "").strip()[:300]
                    if detail and detail not in err_text:
                        err_text = f"{err_text} | body={detail}"
                with self._lock:
                    self._connected = False
                    self._state = "error"
                    self._last_error = err_text
                logger.warning("Firestore listener error: %s", err_text)
                if status_code in (401, 403):
                    try:
                        self.wt.get_firebase_id_token(force_refresh=True)
                    except Exception as auth_err:
                        logger.warning("Firebase token refresh failed during listener recovery: %s", auth_err)
                    wait_seconds = max(backoff, 30.0)
                    backoff = min(wait_seconds * 2.0, 300.0)
                else:
                    wait_seconds = backoff
                    backoff = min(backoff * 2.0, 30.0)

            if self._stop_event.is_set():
                break
            self._stop_event.wait(timeout=wait_seconds)
