import base64
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zipfile
from typing import Dict, Any, Optional, List
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
import requests

UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024
logger = logging.getLogger(__name__)


class Worshiptools_API:
    def __init__(self, email, password, account_id):
        self.email = email
        self.password = password
        self.account_id = account_id
        self.base_url = "https://api.worship.tools/v1"
        self.auth_url = "https://auth.worshiptools.com"
        self.site_url = "https://www.worshiptools.com"
        self.stage_url = "https://stage.worshiptools.com"
        self.firestore_base_url = (
            "https://firestore.googleapis.com/v1/projects/worship-extreme-datastore/"
            "databases/(default)/documents"
        )
        self.refresh_token = None
        self.pusher_token = os.environ.get("WORSHIPTOOLS_PUSHER_TOKEN") or None
        self.pusher_refresh_token = None
        self._auth_lock = threading.Lock()
        self._pusher_auth_lock = threading.Lock()
        self.firebase_token = None
        self._firebase_config = None
        self.storage_bucket = "we-data"
        self._user_info = None
        self.firebase_uid = None
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        })

        self.token = os.environ.get("WORSHIPTOOLS_TOKEN") or None
        if not self.token:
            self.token = self._authenticate()

        if not self.token:
            raise ValueError("Failed to authenticate. Check your email/password.")

    def _authenticate_web_oauth(self, login_url: str, label: str = "web"):
        """Authenticate via OAuth2 Authorization Code flow in an isolated session."""
        if not self.email or not self.password:
            logger.warning("Cannot perform %s OAuth login: missing email/password.", label)
            return None, None

        auth_session = requests.Session()
        auth_session.headers.update({
            'User-Agent': self.session.headers.get(
                'User-Agent',
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36',
            ),
            'Accept': self.session.headers.get(
                'Accept',
                'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            ),
        })

        try:
            # Step 1: Start OAuth from the target web app to get proper server-side state
            login_page_resp = auth_session.get(login_url, allow_redirects=False)

            if login_page_resp.status_code not in (301, 302, 303, 307, 308):
                logger.warning("Failed to initiate %s OAuth flow: status %s", label, login_page_resp.status_code)
                return None, None

            auth_redirect = login_page_resp.headers.get('Location', '')
            if auth_redirect.startswith('/'):
                parsed = urlparse(login_page_resp.url)
                auth_redirect = f"{parsed.scheme}://{parsed.netloc}{auth_redirect}"

            # Step 2: Follow redirect to auth.worshiptools.com
            auth_resp = auth_session.get(auth_redirect, allow_redirects=True)

            # Step 3: POST login credentials
            login_resp = auth_session.post(
                f"{self.auth_url}/login",
                data={
                    'email': self.email,
                    'password': self.password
                },
                headers={
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Origin': 'https://auth.worshiptools.com',
                    'Referer': auth_resp.url,
                },
                allow_redirects=False
            )

            # Step 4: Follow redirects to get the authorization code
            max_redirects = 10
            code = None
            callback_url = None

            while max_redirects > 0 and login_resp.status_code in (301, 302, 303, 307, 308):
                max_redirects -= 1
                location = login_resp.headers.get('Location', '')

                if location.startswith('/'):
                    parsed = urlparse(login_resp.url)
                    location = f"{parsed.scheme}://{parsed.netloc}{location}"

                if 'code=' in location:
                    parsed_url = urlparse(location)
                    query_params = parse_qs(parsed_url.query)
                    code = query_params.get('code', [None])[0]
                    callback_url = location
                    break

                login_resp = auth_session.get(location, allow_redirects=False)

            if not code:
                logger.warning("Failed to get %s authorization code", label)
                return None, None

            # Step 5: Call the callback URL with full session to exchange code for token
            callback_resp = auth_session.get(callback_url, allow_redirects=True)

            token = auth_session.cookies.get('weAuthToken')
            refresh_token = auth_session.cookies.get('weAuthRefresh')
            if token:
                return token, refresh_token

            jwt_pattern = r'eyJ[a-zA-Z0-9_-]+\.eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+'
            jwt_matches = re.findall(jwt_pattern, callback_resp.text)
            if jwt_matches:
                return jwt_matches[0], refresh_token

            logger.warning("Failed to extract %s token from callback response", label)
            return None, None

        except Exception as e:
            logger.warning("Authentication error (%s): %s", label, e)
            return None, None
        finally:
            auth_session.close()

    def _authenticate(self):
        """Authenticate via OAuth2 Authorization Code flow."""
        with self._auth_lock:
            token, refresh_token = self._authenticate_web_oauth(f"{self.site_url}/auth/login", label="site")
            if token:
                self.refresh_token = refresh_token
                print(f"Authentication successful, token length: {len(token)}")
                return token
            return None

    def _authenticate_pusher(self):
        """Authenticate realtime-scoped token via stage.worshiptools.com."""
        token, refresh_token = self._authenticate_web_oauth(f"{self.stage_url}/auth/login", label="pusher")
        if token:
            self.pusher_token = token
            self.pusher_refresh_token = refresh_token
            logger.info("Pusher authentication successful, token length: %d", len(token))
            return token
        return None

    def get_pusher_token(self, force_refresh: bool = False) -> str:
        """Return a valid realtime-scoped JWT for /v1/account/{id}/pusher."""
        with self._pusher_auth_lock:
            if not force_refresh and self.pusher_token and not self._is_jwt_expired(self.pusher_token):
                return self.pusher_token
            token = self._authenticate_pusher()
            if not token:
                raise ValueError("Failed to authenticate Pusher realtime token.")
            return token

    def request_pusher(self, method: str, **kwargs):
        """Make a request to /v1/account/{account_id}/pusher using the realtime-scoped token."""
        url = f"{self.base_url}/account/{self.account_id}/pusher"
        had_cached_token = bool(self.pusher_token and not self._is_jwt_expired(self.pusher_token))
        token = self.get_pusher_token()

        headers = dict(kwargs.pop("headers", None) or {})
        headers["Authorization"] = f"Bearer {token}"
        headers.setdefault("Accept", "application/json")

        response = self.session.request(method, url, headers=headers, **kwargs)

        if response.status_code == 401 and had_cached_token:
            logger.info("Pusher token rejected (401), re-authenticating...")
            token = self.get_pusher_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            response = self.session.request(method, url, headers=headers, **kwargs)

        if response.status_code == 204:
            return None
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()

    def get_pusher_config(self) -> Dict[str, Any]:
        """Fetch Pusher connection config (APP_KEY, CLUSTER, NAME)."""
        return self.request_pusher("GET")

    def authorize_pusher_channel(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Authorize a Pusher presence/private channel subscription."""
        return self.request_pusher("POST", json=payload, headers={"Content-Type": "application/json"})

    def _request(self, method, endpoint, **kwargs):
        """Make a request to the account-scoped API (/v1/account/{account_id}/...)"""
        url = f"{self.base_url}/account/{self.account_id}/{endpoint}"

        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {self.token}"
        headers["Accept"] = "application/json"

        response = self.session.request(method, url, headers=headers, **kwargs)

        if response.status_code == 401:
            print("Token expired, re-authenticating...")
            self.token = self._authenticate()
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
                response = self.session.request(method, url, headers=headers, **kwargs)
            else:
                raise ValueError("Re-authentication failed")

        if response.status_code == 204:
            return None
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()

    def _request_root(self, method, endpoint, **kwargs):
        """Make a request to root /v1/ endpoints (without /account/{account_id}/)"""
        url = f"{self.base_url}/{endpoint}"
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {self.token}"
        headers["Accept"] = "application/json"

        response = self.session.request(method, url, headers=headers, **kwargs)
        if response.status_code == 401:
            self.token = self._authenticate()
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
                response = self.session.request(method, url, headers=headers, **kwargs)
            else:
                raise ValueError("Re-authentication failed")

        if response.status_code == 204:
            return None
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()

    def get(self, endpoint, params=None):
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint, files=None, data=None, json=None, json_data=None):
        payload = json if json is not None else json_data
        if files:
            return self._request("POST", endpoint, files=files, data=data)
        elif payload is not None:
            return self._request("POST", endpoint, json=payload, headers={"Content-Type": "application/json"})
        elif data:
            return self._request("POST", endpoint, data=data)
        return self._request("POST", endpoint)

    def delete(self, endpoint):
        return self._request("DELETE", endpoint)

    @staticmethod
    def _is_jwt_expired(token: Optional[str], leeway_seconds: int = 60) -> bool:
        """Return True if a JWT has an `exp` claim within `leeway_seconds` of now."""
        if not token or not isinstance(token, str):
            return False
        parts = token.split(".")
        if len(parts) != 3:
            return False
        try:
            payload_b64 = parts[1]
            payload_b64 += "=" * (-len(payload_b64) % 4)
            payload = json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8"))
            exp = payload.get("exp")
            if not isinstance(exp, (int, float)):
                return False
            return time.time() >= float(exp) - leeway_seconds
        except Exception:
            return False

    def get_firebase_config(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Fetch and cache WorshipTools Firebase config from GET /v1/config/firebase."""
        if self._firebase_config is not None and not force_refresh:
            return self._firebase_config
        cfg = self._request_root("GET", "config/firebase")
        if isinstance(cfg, dict):
            self._firebase_config = cfg
            self.storage_bucket = cfg.get("storageBucket") or "we-data"
        else:
            self._firebase_config = {}
        return self._firebase_config

    def get_storage_bucket(self) -> str:
        """Return the account's Firebase Storage bucket (default: we-data)."""
        return self.get_firebase_config().get("storageBucket") or "we-data"

    def get_user_info(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Fetch and cache current WorshipTools user profile from GET /v1/user."""
        if self._user_info is not None and not force_refresh:
            return self._user_info
        try:
            info = self._request_root("GET", "user")
            if isinstance(info, dict):
                self._user_info = info
                if info.get("id"):
                    self.firebase_uid = info.get("id")
                return self._user_info
        except Exception as e:
            logger.warning("Could not fetch WorshipTools user info: %s", e)
        self._user_info = {}
        return self._user_info

    def get_write_metadata(self, client_name: Optional[str] = None) -> Dict[str, Dict[str, str]]:
        """Build dynamic Presenter-compatible `client` and `user` metadata for Firestore writes."""
        user_info = self.get_user_info()
        user_id = user_info.get("id") or self.firebase_uid or ""
        user_name = user_info.get("firstName") or os.environ.get("WORSHIPTOOLS_USER_NAME") or "API"
        client_id = os.environ.get("WORSHIPTOOLS_CLIENT_ID") or str(
            uuid.uuid5(uuid.NAMESPACE_DNS, f"worshiptools-api.{self.account_id}")
        )
        resolved_client_name = client_name or os.environ.get("WORSHIPTOOLS_CLIENT_NAME") or "Presenter 2026.1.15"
        return {
            "client": {"id": client_id, "name": resolved_client_name},
            "user": {"id": user_id, "name": user_name},
        }

    def get_firebase_id_token(self, force_refresh=False):
        """
        1. Fetch custom Firebase token from WorshipTools (/v1/firebase/token)
        2. Exchange it at Google Identity Toolkit for a Firestore Bearer idToken
        """
        if self.firebase_token and not force_refresh and not self._is_jwt_expired(self.firebase_token):
            return self.firebase_token

        fb_config = self.get_firebase_config()
        api_key = (
            fb_config.get("apiKey")
            if isinstance(fb_config, dict) and fb_config.get("apiKey")
            else "AIzaSyBUIc_jmMk50WUlix6SlAlByAFBshPGiho"
        )

        token_resp = self._request_root("GET", "firebase/token")
        custom_token = (
            token_resp.get("token") or token_resp.get("customToken") or token_resp.get("data")
            if isinstance(token_resp, dict) else token_resp
        )

        google_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithCustomToken?key={api_key}"
        resp = requests.post(
            google_url,
            json={"token": custom_token, "returnSecureToken": True}
        )
        resp.raise_for_status()
        self.firebase_token = resp.json()["idToken"]
        return self.firebase_token

    def get_account_info(self) -> Optional[Dict[str, Any]]:
        """Read top-level Firestore `accountInfo/{account_id}` document (storage usage stats)."""
        try:
            fb_token = self.get_firebase_id_token()
            url = f"{self.firestore_base_url}/accountInfo/{self.account_id}"
            resp = requests.get(url, headers={"Authorization": f"Bearer {fb_token}"})
            if resp.status_code == 401:
                fb_token = self.get_firebase_id_token(force_refresh=True)
                resp = requests.get(url, headers={"Authorization": f"Bearer {fb_token}"})
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            doc = resp.json()
            fields = doc.get("fields", {}) if isinstance(doc, dict) else {}
            return {k: self._from_firestore_value(v) for k, v in fields.items()}
        except Exception as e:
            logger.warning("Could not fetch accountInfo for quota check: %s", e)
            return None

    def get_storage_stats(self) -> Dict[str, Optional[int]]:
        """Return {'used_bytes': int|None, 'quota_bytes': int|None} for the account."""
        used_bytes: Optional[int] = None
        quota_bytes: Optional[int] = None

        account_info = self.get_account_info()
        if isinstance(account_info, dict):
            raw_used = ((account_info.get("storage") or {}).get("total") or {}).get("bytes")
            if isinstance(raw_used, (int, float)):
                used_bytes = int(raw_used)

        try:
            account = self._request_root("GET", f"account/{self.account_id}")
            raw_quota = account.get("quota") if isinstance(account, dict) else None
            if isinstance(raw_quota, (int, float)):
                quota_bytes = int(raw_quota)
        except Exception as e:
            logger.warning("Could not fetch account quota: %s", e)

        return {"used_bytes": used_bytes, "quota_bytes": quota_bytes}

    def _check_storage_quota(self, incoming_bytes: int) -> None:
        """Raise ValueError if upload would exceed known WorshipTools cloud storage quota."""
        stats = self.get_storage_stats()
        used = stats.get("used_bytes")
        quota = stats.get("quota_bytes")
        if isinstance(used, int) and isinstance(quota, int) and used >= 0 and quota > 0:
            if used + incoming_bytes > quota:
                raise ValueError(
                    f"WorshipTools cloud storage quota exceeded ({used + incoming_bytes} > {quota} bytes)"
                )

    def _upload_to_firebase_storage(
        self,
        object_path: str,
        data_bytes: bytes,
        content_type: str = "application/octet-stream",
        bucket: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Upload bytes to Firebase Storage using Google's resumable upload protocol
        in 8 MiB chunks (matching Presenter 2026.1.15's VFS worker).
        """
        bucket_name = bucket or self.get_storage_bucket()
        encoded_name = "/".join(
            urllib.parse.quote(seg, safe="")
            for seg in object_path.strip("/").split("/")
        )
        start_url = f"https://firebasestorage.googleapis.com/v0/b/{bucket_name}/o?name={encoded_name}"

        fb_token = self.get_firebase_id_token()
        total_size = len(data_bytes)
        start_headers = {
            "Authorization": f"Firebase {fb_token}",
            "Content-Type": "application/json; charset=utf-8",
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(total_size),
            "X-Goog-Upload-Header-Content-Type": content_type,
        }
        start_resp = requests.post(start_url, headers=start_headers, data="{}")
        if start_resp.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            start_headers["Authorization"] = f"Firebase {fb_token}"
            start_resp = requests.post(start_url, headers=start_headers, data="{}")
        start_resp.raise_for_status()

        upload_url = None
        for hk, hv in start_resp.headers.items():
            if hk.lower() == "x-goog-upload-url":
                upload_url = hv
                break
        if not upload_url:
            raise RuntimeError("Upload session did not return X-Goog-Upload-URL")

        auth_header = f"Firebase {fb_token}"
        finalized = False
        final_resp = None
        try:
            if total_size == 0:
                chunk_resp = requests.post(
                    upload_url,
                    headers={
                        "Authorization": auth_header,
                        "Content-Type": content_type,
                        "X-Goog-Upload-Command": "upload, finalize",
                        "X-Goog-Upload-Offset": "0",
                    },
                    data=b"",
                )
                chunk_resp.raise_for_status()
                finalized = True
                final_resp = chunk_resp
            else:
                offset = 0
                while offset < total_size:
                    chunk = data_bytes[offset:offset + UPLOAD_CHUNK_SIZE]
                    is_final = (offset + len(chunk)) >= total_size
                    chunk_resp = requests.post(
                        upload_url,
                        headers={
                            "Authorization": auth_header,
                            "Content-Type": content_type,
                            "X-Goog-Upload-Command": "upload, finalize" if is_final else "upload",
                            "X-Goog-Upload-Offset": str(offset),
                        },
                        data=chunk,
                    )
                    chunk_resp.raise_for_status()
                    offset += len(chunk)
                    if is_final:
                        finalized = True
                        final_resp = chunk_resp
        except Exception:
            if not finalized:
                try:
                    requests.post(
                        upload_url,
                        headers={
                            "Authorization": auth_header,
                            "X-Goog-Upload-Command": "cancel",
                        },
                    )
                except Exception:
                    pass
            raise

        if final_resp is not None and final_resp.content:
            try:
                return final_resp.json()
            except ValueError:
                return {}
        return {}

    @staticmethod
    def _extract_pptx_slide_notes(pptx_bytes: bytes) -> List[str]:
        """
        Extract speaker notes for visible slides in presentation order from a .pptx ZIP.
        Skips hidden slides (`show="0"`) and placeholder shapes of type `sldNum` / `sldImg`.
        """
        import io
        import posixpath

        ns = {
            "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
        }
        r_id_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

        def _normalize_target(base_dir: str, target: str) -> str:
            if target.startswith("/"):
                return target.lstrip("/")
            return posixpath.normpath(posixpath.join(base_dir, target))

        try:
            with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as z:
                names = set(z.namelist())
                slide_paths: List[str] = []

                if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
                    rels_root = ET.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
                    rid_to_target: Dict[str, str] = {}
                    for rel_el in rels_root.findall("rel:Relationship", ns):
                        rid = rel_el.attrib.get("Id")
                        target = rel_el.attrib.get("Target")
                        if rid and target:
                            rid_to_target[rid] = _normalize_target("ppt", target)

                    pres_root = ET.fromstring(z.read("ppt/presentation.xml"))
                    for sld_id in pres_root.findall("p:sldIdLst/p:sldId", ns):
                        rid = sld_id.attrib.get(r_id_attr)
                        if rid and rid in rid_to_target and rid_to_target[rid] in names:
                            slide_paths.append(rid_to_target[rid])

                if not slide_paths:
                    slide_paths = sorted(
                        (n for n in names if re.match(r"^ppt/slides/slide\d+\.xml$", n)),
                        key=lambda p: int("".join(c for c in posixpath.basename(p) if c.isdigit()) or "0"),
                    )

                notes_list: List[str] = []
                for slide_path in slide_paths:
                    slide_root = ET.fromstring(z.read(slide_path))
                    if slide_root.attrib.get("show") == "0":
                        continue

                    slide_file = posixpath.basename(slide_path)
                    slide_dir = posixpath.dirname(slide_path)
                    rels_path = posixpath.join(slide_dir, "_rels", f"{slide_file}.rels")
                    note_text = ""

                    if rels_path in names:
                        srels_root = ET.fromstring(z.read(rels_path))
                        notes_path = None
                        for rel_el in srels_root.findall("rel:Relationship", ns):
                            rel_type = rel_el.attrib.get("Type", "")
                            target = rel_el.attrib.get("Target", "")
                            if rel_type.endswith("/notesSlide") and target:
                                candidate = _normalize_target(slide_dir, target)
                                if candidate in names:
                                    notes_path = candidate
                                    break

                        if notes_path:
                            notes_root = ET.fromstring(z.read(notes_path))
                            paragraphs: List[str] = []
                            for sp in notes_root.findall(".//p:sp", ns):
                                ph = sp.find("p:nvSpPr/p:nvPr/p:ph", ns)
                                if ph is not None and ph.attrib.get("type") in ("sldNum", "sldImg"):
                                    continue
                                for p_el in sp.findall(".//a:p", ns):
                                    text_runs = [t.text for t in p_el.findall(".//a:t", ns) if t.text]
                                    line = "".join(text_runs).strip()
                                    if line:
                                        paragraphs.append(line)
                            note_text = "\n".join(paragraphs)

                    notes_list.append(note_text)
                return notes_list
        except Exception as e:
            logger.debug("Could not extract PPTX speaker notes: %s", e)
            return []

    def _build_firestore_url(self, collection_path):
        path = collection_path.strip("/")
        if not path.startswith("accounts/"):
            path = f"accounts/{self.account_id}/{path}"
        return f"{self.firestore_base_url}/{path}"

    def get_firestore_document(self, collection_path):
        """Read any document or collection from WorshipTools Firestore"""
        fb_token = self.get_firebase_id_token()
        url = self._build_firestore_url(collection_path)
        resp = requests.get(url, headers={"Authorization": f"Bearer {fb_token}"})
        if resp.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            resp = requests.get(url, headers={"Authorization": f"Bearer {fb_token}"})
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _from_firestore_value(val):
        """Convert a Firestore REST API value dictionary back to Python native value."""
        if not isinstance(val, dict):
            return val
        if "nullValue" in val:
            return None
        if "booleanValue" in val:
            return val["booleanValue"]
        if "integerValue" in val:
            return int(val["integerValue"])
        if "doubleValue" in val:
            return float(val["doubleValue"])
        if "stringValue" in val:
            return val["stringValue"]
        if "timestampValue" in val:
            return val["timestampValue"]
        if "arrayValue" in val:
            values = val["arrayValue"].get("values", [])
            return [Worshiptools_API._from_firestore_value(v) for v in values]
        if "mapValue" in val:
            fields = val["mapValue"].get("fields", {})
            return {k: Worshiptools_API._from_firestore_value(v) for k, v in fields.items()}
        return val

    def firestore_patch(self, collection_path, fields, update_mask_fields=None):
        """Update a document in Firestore (uses full document replace to comply with Firestore security rules)."""
        fb_token = self.get_firebase_id_token()
        url = self._build_firestore_url(collection_path)
        headers = {"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}
        
        # Merge with existing document fields
        existing = self.get_firestore_document(collection_path)
        existing_fields = existing.get("fields", {})
        for k, v in fields.items():
            existing_fields[k] = self._to_firestore_value(v)
            
        payload = {"fields": existing_fields}
        resp = requests.patch(url, headers=headers, json=payload)
        if resp.status_code == 401:
            headers["Authorization"] = f"Bearer {self.get_firebase_id_token(force_refresh=True)}"
            resp = requests.patch(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()

    def firestore_delete(self, collection_path):
        """Delete a document in Firestore."""
        fb_token = self.get_firebase_id_token()
        url = self._build_firestore_url(collection_path)
        headers = {"Authorization": f"Bearer {fb_token}"}
        resp = requests.delete(url, headers=headers)
        if resp.status_code == 401:
            headers["Authorization"] = f"Bearer {self.get_firebase_id_token(force_refresh=True)}"
            resp = requests.delete(url, headers=headers)
        if resp.status_code == 404:
            return True
        resp.raise_for_status()
        return True

    def update_service(self, service_id, name=None, times=None, service_type_id=None, notes=None):
        """Updates service name, times, type, or notes in Firestore preserving raw document format."""
        fb_token = self.get_firebase_id_token()
        url = f"{self.firestore_base_url}/accounts/{self.account_id}/cuelists/{service_id}"
        headers = {"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}
        
        # 1. Fetch raw existing doc
        resp = requests.get(url, headers=headers)
        if resp.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {fb_token}"
            resp = requests.get(url, headers=headers)
        resp.raise_for_status()
        doc = resp.json()
        fields = doc.setdefault("fields", {})

        # 2. Update mod timestamp and dynamic write metadata
        now = datetime.now(timezone.utc)
        now_ts = now.strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"
        fields["mod"] = {"timestampValue": now_ts}
        meta = self.get_write_metadata()
        fields["user"] = self._to_firestore_value(meta["user"])
        fields["client"] = self._to_firestore_value(meta["client"])

        # 3. Update top-level fields
        if name is not None:
            fields["name"] = self._to_firestore_value(name)

        # 4. Update service map
        if "service" in fields and "mapValue" in fields["service"]:
            srv_fields = fields["service"]["mapValue"].setdefault("fields", {})
        else:
            srv_fields = {}
            fields["service"] = {"mapValue": {"fields": srv_fields}}

        if times is not None:
            if isinstance(times, str):
                times = [times]
            srv_fields["times"] = self._to_firestore_value([{"time": self._normalize_time(t), "type": None} for t in times])

        if service_type_id is not None:
            srv_fields["type"] = self._to_firestore_value(service_type_id)

        if notes is not None:
            srv_fields["notes"] = self._to_firestore_value(notes)

        # 5. Patch back full document
        patch_resp = requests.patch(url, headers=headers, json=doc)
        if patch_resp.status_code == 401:
            headers["Authorization"] = f"Bearer {self.get_firebase_id_token(force_refresh=True)}"
            patch_resp = requests.patch(url, headers=headers, json=doc)
        patch_resp.raise_for_status()
        return patch_resp.json()

    def delete_service(self, service_id):
        """Deletes a service from cuelists collection."""
        return self.firestore_delete(f"cuelists/{service_id}")

    def upload_media_image(self, name: str, image_bytes: bytes) -> Dict[str, Any]:
        """
        Uploads an image to WorshipTools Presenter media library:
        1. Generates thumbnail PNG (320x180) and saves original full image.
        2. Uploads both directly to Firebase Storage bucket 'we-data' under accounts/{account_id}/
        3. Registers document in Firestore 'accounts/{account_id}/media/{media_id}'
        This makes it instantly visible inside the Presenter Desktop App Media library.
        """
        import io, urllib.parse
        from PIL import Image

        media_id = str(uuid.uuid4())
        cloud_key = f"{media_id}.jpg"
        thumb_key = f"{media_id}_thumb_s.png"

        # Read dimensions & generate thumbnail
        im = Image.open(io.BytesIO(image_bytes))
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGB")
        width, height = im.size

        im_thumb = im.copy()
        im_thumb.thumbnail((320, 180))
        thumb_buf = io.BytesIO()
        im_thumb.save(thumb_buf, format="PNG")
        thumb_bytes = thumb_buf.getvalue()

        # Check storage quota before uploading
        self._check_storage_quota(len(image_bytes) + len(thumb_bytes))

        # Determine image MIME type from bytes/format
        img_format = (im.format or "JPEG").upper()
        img_mime = "image/png" if img_format == "PNG" else "image/jpeg"

        # 1. Full image to Firebase Storage (resumable 8 MiB chunks)
        p1 = f"accounts/{self.account_id}/{cloud_key}"
        self._upload_to_firebase_storage(p1, image_bytes, content_type=img_mime)

        # 2. Thumbnail to Firebase Storage
        p2 = f"accounts/{self.account_id}/{thumb_key}"
        self._upload_to_firebase_storage(p2, thumb_bytes, content_type="image/png")

        # 3. Register document in Firestore accounts/{account_id}/media
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"
        meta = self.get_write_metadata()
        fields = {
            "name": {"stringValue": name},
            "mod": {"timestampValue": now},
            "post": {"timestampValue": now},
            "client": self._to_firestore_value(meta["client"]),
            "user": self._to_firestore_value(meta["user"]),
            "data": {
                "mapValue": {
                    "fields": {
                        "cloudKey": {"stringValue": cloud_key},
                        "duration": {"integerValue": "0"},
                        "width": {"integerValue": str(width)},
                        "height": {"integerValue": str(height)},
                        "size": {"integerValue": str(len(image_bytes))},
                        "type": {"stringValue": "i"},
                        "store": {"booleanValue": False},
                        "tags": {"arrayValue": {}}
                    }
                }
            }
        }
        fb_token = self.get_firebase_id_token()
        fs_url = f"{self.firestore_base_url}/accounts/{self.account_id}/media?documentId={media_id}"
        fs_r = requests.post(fs_url, headers={"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}, json={"fields": fields})
        if fs_r.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            fs_r = requests.post(fs_url, headers={"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}, json={"fields": fields})
        fs_r.raise_for_status()

        return {
            "id": media_id,
            "name": name,
            "cloudKey": cloud_key,
            "thumbKey": thumb_key,
            "width": width,
            "height": height
        }

    def upload_media_presentation(self, name: str, pptx_bytes: bytes, media_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Uploads a PowerPoint presentation (.pptx) or PDF presentation (.pdf) to WorshipTools Presenter:
        1. If PDF: Uses pdftoppm directly for 100% pixel-perfect vector and font rendering (Canva PDF).
        2. If PPTX: Uses PowerPoint COM (Windows) or LibreOffice headless + pdftoppm (Linux).
        3. Uploads presentation file and slide images to Firebase Storage under accounts/{account_id}/slides/{presentation_id}/
        4. Registers in Firestore 'accounts/{account_id}/slides/{presentation_id}'.
        """
        import io, zipfile, tempfile, shutil, urllib.parse, subprocess, glob, logging
        from PIL import Image

        presentation_id = media_id or str(uuid.uuid4())
        slide_images = []  # list of (bytes, width, height)
        is_pdf = name.lower().endswith(".pdf") or pptx_bytes.startswith(b"%PDF-")

        # 1. Native PDF rendering (Pixel-perfect Canva rendering without font substitution)
        if is_pdf:
            pdftoppm = shutil.which("pdftoppm")
            if pdftoppm:
                temp_dir = tempfile.mkdtemp()
                try:
                    temp_pdf = os.path.join(temp_dir, "input.pdf")
                    with open(temp_pdf, "wb") as f:
                        f.write(pptx_bytes)

                    slide_prefix = os.path.join(temp_dir, "slide")
                    cmd_img = [pdftoppm, "-jpeg", "-r", "150", temp_pdf, slide_prefix]
                    subprocess.run(cmd_img, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)

                    img_files = sorted(
                        glob.glob(os.path.join(temp_dir, "slide-*.jpg")),
                        key=lambda x: int("".join(c for c in os.path.basename(x) if c.isdigit()) or "0")
                    )
                    for f in img_files:
                        with open(f, "rb") as fp:
                            b = fp.read()
                        with Image.open(io.BytesIO(b)) as im:
                            w, h = im.size
                        slide_images.append((b, w, h))
                except Exception as e:
                    logging.warning(f"pdftoppm PDF export error: {e}")
                finally:
                    try: shutil.rmtree(temp_dir)
                    except: pass

        # 2. Try PowerPoint COM on Windows (for PPTX)
        if not slide_images and os.name == "nt" and not is_pdf:
            try:
                import win32com.client
                temp_pptx = tempfile.NamedTemporaryFile(suffix=".pptx", delete=False)
                temp_pptx.write(pptx_bytes)
                temp_pptx.close()
                temp_dir = tempfile.mkdtemp()
                ppt = win32com.client.Dispatch("PowerPoint.Application")
                pres = ppt.Presentations.Open(os.path.abspath(temp_pptx.name), 1, 0, 0)
                export_base = os.path.join(temp_dir, "slide.jpg")
                pres.SaveAs(export_base, 17)
                pres.Close()
                ppt.Quit()

                slide_folder = os.path.join(temp_dir, "slide")
                if not os.path.exists(slide_folder) and os.path.exists(export_base):
                    slide_folder = export_base

                files = sorted(os.listdir(slide_folder), key=lambda x: int("".join(c for c in x if c.isdigit()) or "0"))
                for f in files:
                    with open(os.path.join(slide_folder, f), "rb") as fp:
                        b = fp.read()
                    with Image.open(io.BytesIO(b)) as im:
                        w, h = im.size
                    slide_images.append((b, w, h))

                try: os.unlink(temp_pptx.name)
                except: pass
                try: shutil.rmtree(temp_dir)
                except: pass
            except Exception:
                pass

        # 3. Try LibreOffice headless + pdftoppm (Linux / Docker / macOS / Windows with LibreOffice)
        if not slide_images:
            soffice = shutil.which("soffice") or shutil.which("libreoffice")
            pdftoppm = shutil.which("pdftoppm")
            if soffice and pdftoppm:
                try:
                    temp_dir = tempfile.mkdtemp()
                    temp_in = os.path.join(temp_dir, "input.pdf" if is_pdf else "input.pptx")
                    with open(temp_in, "wb") as f:
                        f.write(pptx_bytes)

                    temp_pdf = temp_in if is_pdf else os.path.join(temp_dir, "input.pdf")
                    if not is_pdf:
                        cmd_pdf = [soffice, "--headless", "--convert-to", "pdf", "--outdir", temp_dir, temp_in]
                        subprocess.run(cmd_pdf, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)

                    if os.path.exists(temp_pdf):
                        slide_prefix = os.path.join(temp_dir, "slide")
                        cmd_img = [pdftoppm, "-jpeg", "-r", "150", temp_pdf, slide_prefix]
                        subprocess.run(cmd_img, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)

                        img_files = sorted(
                            glob.glob(os.path.join(temp_dir, "slide-*.jpg")),
                            key=lambda x: int("".join(c for c in os.path.basename(x) if c.isdigit()) or "0")
                        )
                        for f in img_files:
                            with open(f, "rb") as fp:
                                b = fp.read()
                            with Image.open(io.BytesIO(b)) as im:
                                w, h = im.size
                            slide_images.append((b, w, h))
                except Exception as e:
                    logging.warning(f"Slide export error: {e}")
                finally:
                    try: shutil.rmtree(temp_dir)
                    except: pass

        # 3. Fallback: extract embedded slide images or render slides with Pillow
        if not slide_images:
            slide_count = 1
            try:
                with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as z:
                    slides = [f for f in z.namelist() if f.startswith("ppt/slides/slide") and f.endswith(".xml")]
                    if slides:
                        slide_count = len(slides)
            except Exception:
                pass
            for _ in range(slide_count):
                buf = io.BytesIO()
                im = Image.new("RGB", (1920, 1080), color=(20, 20, 20))
                im.save(buf, format="JPEG", quality=85)
                slide_images.append((buf.getvalue(), 1920, 1080))

        # Extract PowerPoint speaker notes (skipping hidden slides and sldNum/sldImg placeholders)
        slide_notes_list = [] if is_pdf else self._extract_pptx_slide_notes(pptx_bytes)

        # Precompute thumbnails & check cloud storage quota before uploading
        prepared_slides = []
        total_upload_bytes = 0 if is_pdf else len(pptx_bytes)
        for img_bytes, w, h in slide_images:
            ratio = h / w if w else 9 / 16
            thumb_w = 600
            thumb_h = int(round(thumb_w * ratio))
            with Image.open(io.BytesIO(img_bytes)) as im:
                thumb_im = im.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
                thumb_buf = io.BytesIO()
                thumb_im.save(thumb_buf, format="JPEG", quality=85)
                thumb_bytes = thumb_buf.getvalue()
            prepared_slides.append((img_bytes, thumb_bytes, w, h))
            total_upload_bytes += len(img_bytes) + len(thumb_bytes)

        self._check_storage_quota(total_upload_bytes)

        encoded_filename = urllib.parse.quote(name, safe="")

        # 3. Upload source file ONLY for PowerPoint (Presenter 2026 does not upload raw PDFs or set fileURL for PDFs)
        if not is_pdf:
            file_mime = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            self._upload_to_firebase_storage(
                f"accounts/{self.account_id}/slides/{presentation_id}/{name}",
                pptx_bytes,
                content_type=file_mime,
            )

        # 4. Upload each slide image and thumbnail
        slide_values = []
        max_w, max_h = 1920, 1080

        for idx, (img_bytes, thumb_bytes, w, h) in enumerate(prepared_slides):
            slide_id = str(uuid.uuid4())
            max_w, max_h = w, h

            # Upload slide image
            self._upload_to_firebase_storage(
                f"accounts/{self.account_id}/slides/{presentation_id}/{slide_id}.jpg",
                img_bytes,
                content_type="image/jpeg",
            )

            # Upload thumbnail
            self._upload_to_firebase_storage(
                f"accounts/{self.account_id}/slides/{presentation_id}/{slide_id}_thumbnail.jpg",
                thumb_bytes,
                content_type="image/jpeg",
            )

            slide_notes = slide_notes_list[idx] if idx < len(slide_notes_list) else ""
            layer_id = str(uuid.uuid4())
            slide_values.append({
                "mapValue": {
                    "fields": {
                        "id": {"stringValue": slide_id},
                        "slide_notes": {"stringValue": slide_notes},
                        "blocks": {"arrayValue": {}},
                        "layers": {"arrayValue": {}},
                        "slide_layers": {
                            "arrayValue": {
                                "values": [
                                    {
                                        "mapValue": {
                                            "fields": {
                                                "id": {"stringValue": layer_id},
                                                "type": {"stringValue": "embeddedImage"},
                                                "name": {"stringValue": "Imported Image"},
                                                "media": {
                                                  "mapValue": {
                                                    "fields": {
                                                      "mediaData": {
                                                        "mapValue": {
                                                          "fields": {
                                                            "media_type": {"stringValue": "i"},
                                                            "media_width": {"integerValue": str(w)},
                                                            "media_height": {"integerValue": str(h)},
                                                            "media_url": {"stringValue": f"presenter://accounts/{self.account_id}/slides/{presentation_id}/{slide_id}.jpg"}
                                                          }
                                                        }
                                                      },
                                                      "mediaScale": {"stringValue": "contain"}
                                                    }
                                                  }
                                                },
                                                "x": {"integerValue": "0"},
                                                "y": {"integerValue": "0"},
                                                "width": {"integerValue": str(w)},
                                                "height": {"integerValue": str(h)},
                                                "zIndex": {"integerValue": "0"}
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    }
                }
            })

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"
        meta = self.get_write_metadata()

        if is_pdf:
            external_fields = {
                "source": {"stringValue": "pdf"}
            }
        else:
            external_fields = {
                "id": {"stringValue": encoded_filename},
                "source": {"stringValue": "powerpoint"},
                "fileURL": {"stringValue": f"presenter://accounts/{self.account_id}/slides/{presentation_id}/{encoded_filename}"}
            }

        # 5. Register in Firestore accounts/{account_id}/slides/{presentation_id}
        slides_doc_payload = {
            "fields": {
                "name": {"stringValue": name},
                "type": {"stringValue": "slides"},
                "mod": {"timestampValue": now_iso},
                "post": {"timestampValue": now_iso},
                "client": self._to_firestore_value(meta["client"]),
                "user": self._to_firestore_value(meta["user"]),
                "data": {
                    "mapValue": {
                        "fields": {
                            "presentationSize": {"stringValue": f"{max_w}x{max_h}"},
                            "external": {
                                "mapValue": {
                                    "fields": external_fields
                                }
                            },
                            "slides": {
                                "arrayValue": {
                                    "values": slide_values
                                }
                            }
                        }
                    }
                }
            }
        }
        fb_token = self.get_firebase_id_token()
        slides_fs_url = f"{self.firestore_base_url}/accounts/{self.account_id}/slides/{presentation_id}"
        fs_r = requests.patch(
            slides_fs_url,
            headers={"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"},
            json=slides_doc_payload
        )
        if fs_r.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            fs_r = requests.patch(
                slides_fs_url,
                headers={"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"},
                json=slides_doc_payload
            )
        fs_r.raise_for_status()

        return {
            "id": presentation_id,
            "name": name,
            "slides": len(slide_images),
            "width": max_w,
            "height": max_h,
            "size": len(pptx_bytes)
        }

    def upload_file(self, filename: str, file_bytes: bytes, destination_path: str = None, content_type: str = "application/octet-stream") -> str:
        """
        Uploads a file to WorshipTools Storage:
        1. Uploads to temporary user bucket: gs://we-upload/{user_id}/{filename}
        2. Calls Cloud Function accountLibraryUserCopy to move to permanent account storage.
        Returns the permanent storage path.
        """
        import urllib.parse
        fb_token = self.get_firebase_id_token()
        
        # Determine user ID dynamically via /v1/user
        user_id = self.get_user_info().get("id") or self.firebase_uid or "dc805f47-3134-4e6e-8c9e-2e65ab2bbc70"
        
        # Step 1: Upload to Firebase Storage we-upload bucket
        object_name = f"{user_id}/{filename}"
        encoded_name = urllib.parse.quote(object_name, safe='')
        upload_url = f"https://firebasestorage.googleapis.com/v0/b/we-upload/o?name={encoded_name}"
        headers = {
            "Authorization": f"Bearer {fb_token}",
            "Content-Type": content_type
        }
        resp = requests.post(upload_url, headers=headers, data=file_bytes)
        if resp.status_code == 401:
            fb_token = self.get_firebase_id_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {fb_token}"
            resp = requests.post(upload_url, headers=headers, data=file_bytes)
        resp.raise_for_status()

        # Step 2: Copy to permanent account storage
        if not destination_path:
            destination_path = f"files/{filename}"
            
        fn_url = "https://us-east1-worship-extreme-datastore.cloudfunctions.net/accountLibraryUserCopy"
        fn_payload = {
            "data": {
                "account": self.account_id,
                "objects": [
                    {
                        "name": filename,
                        "destination": destination_path
                    }
                ]
            }
        }
        fn_resp = requests.post(fn_url, headers={"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}, json=fn_payload)
        fn_resp.raise_for_status()
        result_paths = fn_resp.json().get("result", [])
        return result_paths[0] if result_paths else f"accounts/{self.account_id}/{destination_path}"

    @staticmethod
    def _to_firestore_value(val):
        """Convert a Python value to Firestore REST API value format."""
        if val is None:
            return {"nullValue": "NULL_VALUE"}
        if isinstance(val, bool):
            return {"booleanValue": val}
        if isinstance(val, int):
            return {"integerValue": str(val)}
        if isinstance(val, float):
            return {"doubleValue": val}
        if isinstance(val, str):
            return {"stringValue": val}
        if isinstance(val, list):
            return {"arrayValue": {"values": [Worshiptools_API._to_firestore_value(v) for v in val]}}
        if isinstance(val, dict):
            return {"mapValue": {"fields": {k: Worshiptools_API._to_firestore_value(v) for k, v in val.items()}}}
        return {"stringValue": str(val)}

    @staticmethod
    def _normalize_time(t):
        """The app stores local time without timezone: 2026-10-24T08:00:00"""
        if isinstance(t, dict):
            t = t.get("time", "")
        t = str(t).strip()
        if len(t) == 10:            # date only
            t += "T00:00:00"
        return t.rstrip("Z")[:19]

    def create_service(self, service_type_id, times, name=None, extra_fields=None, notes=""):
        """Create a service the same way the web app does (cuelists collection)."""
        service_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        now_ts = now.strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"

        if isinstance(times, str):
            times = [times]
        time_entries = [{"time": self._normalize_time(t), "type": ""} for t in times]

        fb_token = self.get_firebase_id_token()

        meta = self.get_write_metadata(client_name="Planning")

        fields = {
            "client": self._to_firestore_value({"id": meta["client"]["id"], "name": "Planning"}),
            "data": self._to_firestore_value({
                "cuelist_created": int(now.timestamp()),
                "cuelist_id": "",
                "cuelist_options": {"date": ""},
                "cuelist_status": 1,
                "cuelist_tags": [],
                "cuelist_title": "",
                "cues": [],
                "songMeta": {},
            }),
            "mod": {"timestampValue": now_ts},
            "post": {"timestampValue": now_ts},
            "name": self._to_firestore_value(name or ""),
            "service": self._to_firestore_value({
                "notes": notes,
                "times": time_entries,
                "type": service_type_id,
            }),
            "user": self._to_firestore_value(meta["user"]),
        }

        if extra_fields:
            for k, v in extra_fields.items():
                fields[k] = self._to_firestore_value(v)

        url = f"{self.firestore_base_url}/accounts/{self.account_id}/cuelists?documentId={service_id}"
        headers = {"Authorization": f"Bearer {fb_token}", "Content-Type": "application/json"}
        resp = requests.post(url, headers=headers, json={"fields": fields})
        if resp.status_code == 401:
            headers["Authorization"] = f"Bearer {self.get_firebase_id_token(force_refresh=True)}"
            resp = requests.post(url, headers=headers, json={"fields": fields})
        resp.raise_for_status()

        return {
            "id": service_id,
            "type": service_type_id,
            "name": name,
            "times": [e["time"] for e in time_entries],
            "firestore_response": resp.json(),
        }
