import logging
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse
import requests

logger = logging.getLogger(__name__)

class ChurchToolsClient:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Login {self.token}",
            "Accept": "application/json"
        })

    def request(self, method: str, endpoint: str, **kwargs) -> Any:
        url = f"{self.base_url}/api/{endpoint.lstrip('/')}"
        timeout = kwargs.pop("timeout", 30)
        resp = self.session.request(method, url, timeout=timeout, **kwargs)
        if not resp.ok:
            logger.error(f"ChurchTools API {method} {endpoint} failed ({resp.status_code}): {resp.text[:500]}")
        resp.raise_for_status()
        if resp.status_code == 204 or not resp.text.strip():
            return None
        data = resp.json()
        return data.get("data") if isinstance(data, dict) and "data" in data else data

    def get_calendars(self) -> List[Dict[str, Any]]:
        return self.request("GET", "calendars") or []

    def get_calendar_id_by_name(self, name: str) -> Optional[int]:
        target = name.strip().lower()
        for cal in self.get_calendars():
            cal_name = (cal.get("name") or cal.get("nameTranslated") or "").strip().lower()
            if cal_name == target:
                return cal.get("id")
        return None

    def resolve_calendar_ids(self, calendar_refs: List[Any]) -> List[int]:
        """Resolve a list of calendar IDs (int/digit-string) or names into deduplicated integer IDs."""
        if not calendar_refs:
            return []
        calendars = self.get_calendars()
        by_id: Dict[int, Dict[str, Any]] = {}
        by_name: Dict[str, int] = {}
        for cal in calendars:
            cid = cal.get("id")
            if cid is None:
                continue
            try:
                cid_int = int(cid)
            except (TypeError, ValueError):
                continue
            by_id[cid_int] = cal
            for key in ("name", "nameTranslated"):
                raw_name = str(cal.get(key) or "").strip().lower()
                if raw_name and raw_name not in by_name:
                    by_name[raw_name] = cid_int

        resolved: List[int] = []
        seen: Set[int] = set()
        for ref in calendar_refs:
            cid_int: Optional[int] = None
            if isinstance(ref, int) and not isinstance(ref, bool):
                cid_int = ref
            else:
                text = str(ref or "").strip()
                if not text:
                    continue
                if text.isdigit():
                    cid_int = int(text)
                else:
                    cid_int = by_name.get(text.lower())
            if cid_int is not None and cid_int not in seen:
                seen.add(cid_int)
                resolved.append(cid_int)
        return resolved

    def _join_base_url(self, raw_url: Optional[str]) -> Optional[str]:
        text = str(raw_url or "").strip()
        if not text:
            return None
        parsed = urlparse(text)
        if parsed.scheme in ("http", "https"):
            return text
        if not self.base_url:
            return text
        return urljoin(self.base_url + "/", text.lstrip("/"))

    def _normalize_appointment(self, item: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(item, dict):
            return {}
        if isinstance(item.get("base"), dict):
            base = item["base"]
        elif isinstance(item.get("appointment"), dict):
            base = item["appointment"]
        else:
            base = item
        calc = item.get("calculated") if isinstance(item.get("calculated"), dict) else {}

        title = str(base.get("title") or base.get("caption") or "").strip()
        subtitle = str(base.get("subtitle") or base.get("note") or "").strip()
        description = str(base.get("description") or base.get("information") or "").strip()
        start_raw = str(calc.get("startDate") or base.get("startDate") or "").strip()
        end_raw = str(calc.get("endDate") or base.get("endDate") or "").strip()
        all_day = bool(base.get("allDay", False)) or (
            len(start_raw) == 10 and "T" not in start_raw
        )
        is_internal = bool(base.get("isInternal", False))

        cal_obj = base.get("calendar") if isinstance(base.get("calendar"), dict) else {}
        calendar_id = cal_obj.get("id")
        calendar_name = str(cal_obj.get("nameTranslated") or cal_obj.get("name") or "").strip()
        calendar_color = str(cal_obj.get("color") or "").strip() or None
        calendar_ical = str(cal_obj.get("iCalSourceUrl") or "").strip() or None

        addr = base.get("address")
        location_name = ""
        location_address = ""
        if isinstance(addr, dict):
            location_name = str(addr.get("name") or addr.get("meetingAt") or "").strip()
            street = str(addr.get("street") or "").strip()
            zip_code = str(addr.get("zip") or addr.get("postalcode") or "").strip()
            city = str(addr.get("city") or "").strip()
            city_line = " ".join(p for p in (zip_code, city) if p)
            location_address = ", ".join(p for p in (street, city_line) if p)
        elif isinstance(addr, str):
            location_name = addr.strip()
        location = location_name or location_address

        image_obj = base.get("image")
        image_url: Optional[str] = None
        image_focus: Tuple[float, float] = (0.5, 0.5)
        if isinstance(image_obj, dict):
            # ChurchTools imageUrl is a 150px thumbnail; fileUrl/relativeUrl serves the full-res original.
            raw_img_url = (
                image_obj.get("fileUrl")
                or image_obj.get("relativeUrl")
                or image_obj.get("imageUrl")
            )
            image_url = self._join_base_url(raw_img_url)
            focus = (
                image_obj.get("imageOption", {}).get("focus")
                if isinstance(image_obj.get("imageOption"), dict)
                else None
            )
            if isinstance(focus, dict):
                try:
                    fx = float(focus.get("x", 0.5))
                    fy = float(focus.get("y", 0.5))
                    image_focus = (min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0))
                except (TypeError, ValueError):
                    image_focus = (0.5, 0.5)
        elif isinstance(image_obj, str) and image_obj.strip():
            image_url = self._join_base_url(image_obj)

        link = str(base.get("link") or "").strip() or None

        return {
            "id": base.get("id"),
            "title": title,
            "subtitle": subtitle,
            "description": description,
            "start_raw": start_raw,
            "end_raw": end_raw,
            "all_day": all_day,
            "is_internal": is_internal,
            "calendar_id": calendar_id,
            "calendar_name": calendar_name,
            "calendar_color": calendar_color,
            "calendar_ical": calendar_ical,
            "location_name": location_name,
            "location_address": location_address,
            "location": location,
            "image_url": image_url,
            "image_focus": image_focus,
            "link": link,
        }

    def get_appointments(
        self,
        calendar_ids: Optional[List[int]] = None,
        from_date: str = "",
        to_date: str = "",
        include_internal: bool = False,
        exclude_ical_calendars: bool = True,
    ) -> List[Dict[str, Any]]:
        """Fetch and normalize calendar appointments from ChurchTools."""
        if calendar_ids is None:
            resolved_ids: List[int] = []
            for cal in self.get_calendars():
                is_public = bool(cal.get("isPublic", True))
                is_private = bool(cal.get("isPrivate", False))
                has_ical = bool(str(cal.get("iCalSourceUrl") or "").strip())
                if not is_public or is_private:
                    continue
                if exclude_ical_calendars and has_ical:
                    continue
                cid = cal.get("id")
                if cid is not None:
                    resolved_ids.append(int(cid))
        else:
            resolved_ids = [int(cid) for cid in calendar_ids]

        if not resolved_ids:
            return []

        params: List[Tuple[str, Any]] = [("calendar_ids[]", cid) for cid in resolved_ids]
        if from_date:
            params.append(("from", from_date))
        if to_date:
            params.append(("to", to_date))

        raw_items = self.request("GET", "calendars/appointments", params=params) or []
        normalized: List[Dict[str, Any]] = []
        for item in raw_items:
            norm = self._normalize_appointment(item)
            if not norm:
                continue
            if not include_internal and norm.get("is_internal"):
                continue
            normalized.append(norm)

        normalized.sort(key=lambda a: (a.get("start_raw") or "", (a.get("title") or "").lower()))
        return normalized

    def download_image(self, url: str, timeout: int = 20) -> Optional[bytes]:
        """Download an image safely, sending CT auth headers only to the configured CT host."""
        target_url = self._join_base_url(url)
        if not target_url:
            return None
        try:
            base_host = urlparse(self.base_url).netloc.lower() if self.base_url else ""
            target_host = urlparse(target_url).netloc.lower()
            if base_host and target_host == base_host:
                resp = self.session.get(target_url, timeout=timeout)
            else:
                resp = requests.get(target_url, timeout=timeout)
            resp.raise_for_status()
            return resp.content
        except Exception as e:
            logger.warning("Failed to download appointment image %s: %s", target_url, e)
            return None

    def get_events(self, from_date: str, to_date: str, include_services: bool = True) -> List[Dict[str, Any]]:
        params = {"from": from_date, "to": to_date}
        if include_services:
            params["include"] = "eventServices"
        return self.request("GET", "events", params=params) or []

    def get_event(self, event_id: int) -> Dict[str, Any]:
        return self.request("GET", f"events/{event_id}?include=eventServices")

    def get_appointment(self, calendar_id: int, appointment_id: int) -> Dict[str, Any]:
        res = self.request("GET", f"calendars/{calendar_id}/appointments/{appointment_id}")
        return res.get("appointment") if isinstance(res, dict) and "appointment" in res else res

    def get_event_templates(self) -> List[Dict[str, Any]]:
        return self.request("GET", "eventtemplates") or []

    def create_appointment_and_event(self, calendar_id: int, start_iso: str, end_iso: str,
                                    title: str, subtitle: Optional[str] = None,
                                    description: Optional[str] = None) -> Dict[str, Any]:
        """Creates an appointment (which in turn creates the linked CT event)."""
        payload = {
            "title": title,
            "subtitle": subtitle or "",
            "description": description or "",
            "startDate": start_iso,
            "endDate": end_iso,
            "allDay": False,
            "isInternal": False
        }
        res = self.request("POST", f"calendars/{calendar_id}/appointments", json=payload)
        return res

    def update_appointment(self, calendar_id: int, appointment_id: int,
                           title: Optional[str] = None, subtitle: Optional[str] = None,
                           start_iso: Optional[str] = None, end_iso: Optional[str] = None,
                           description: Optional[str] = None) -> Dict[str, Any]:
        appt = self.get_appointment(calendar_id, appointment_id)
        payload = {
            "title": title if title is not None else appt.get("title", ""),
            "subtitle": subtitle if subtitle is not None else (appt.get("subtitle") or ""),
            "description": description if description is not None else (appt.get("description") or ""),
            "startDate": start_iso if start_iso is not None else appt.get("startDate"),
            "endDate": end_iso if end_iso is not None else appt.get("endDate"),
            "allDay": appt.get("allDay", False),
            "isInternal": appt.get("isInternal", False),
            "version": appt.get("version", 1)
        }
        return self.request("PUT", f"calendars/{calendar_id}/appointments/{appointment_id}", json=payload)

    def delete_appointment(self, calendar_id: int, appointment_id: int):
        return self.request("DELETE", f"calendars/{calendar_id}/appointments/{appointment_id}")

    def delete_event(self, event_id: int):
        return self.request("DELETE", f"events/{event_id}")

    # Agenda endpoints
    def get_agenda(self, event_id: int) -> Optional[Dict[str, Any]]:
        try:
            return self.request("GET", f"events/{event_id}/agenda")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def set_agenda(self, event_id: int, calendar_id: int, items: List[Dict[str, Any]], name: str = "Agenda") -> Dict[str, Any]:
        payload = {
            "name": name,
            "series": "",
            "isTemplate": False,
            "calendarId": calendar_id,
            "items": items
        }
        return self.request("PUT", f"events/{event_id}/agenda", json=payload)

    def delete_agenda(self, event_id: int):
        try:
            return self.request("DELETE", f"events/{event_id}/agenda")
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    # Songs endpoints
    def get_songs(self) -> List[Dict[str, Any]]:
        # Paged or full retrieval
        songs = []
        page = 1
        while True:
            res = self.request("GET", f"songs?page={page}&limit=100")
            if not res:
                break
            songs.extend(res)
            if len(res) < 100:
                break
            page += 1
        return songs

    def create_song(self, name: str, author: str = "", ccli: str = "",
                    key: Optional[str] = None, bpm: Optional[str] = None) -> Dict[str, Any]:
        payload = {
            "name": name,
            "author": author or "",
            "ccli": ccli or "",
            "categoryId": 2  # Verschiedenes
        }
        res = self.request("POST", "songs", json=payload)
        song_id = res.get("id")
        
        # Ensure default arrangement exists
        arr_payload = {
            "name": "Standard-Arrangement",
            "isDefault": True,
            "keyOfArrangement": key or "",
            "bpm": bpm or ""
        }
        arr_res = self.request("POST", f"songs/{song_id}/arrangements", json=arr_payload)
        res["default_arrangement_id"] = arr_res.get("id")
        return res

    def delete_song(self, song_id: int):
        return self.request("DELETE", f"songs/{song_id}")
