from datetime import date, datetime, timedelta, timezone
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

    def get_fact_names(self) -> Dict[int, str]:
        """Fact definitions as {factId: name} (Fakten in ChurchTools)."""
        data = self.request("GET", "event/masterdata") or {}
        defs = data.get("facts", []) if isinstance(data, dict) else []
        return {int(f["id"]): str(f.get("nameTranslated") or f.get("name") or "") for f in defs if "id" in f}

    def get_event_facts(self, event_id: int, fact_names: Dict[int, str]) -> Dict[str, Any]:
        """Event facts as {name: value}; empty on error so listings never break."""
        try:
            rows = self.request("GET", f"events/{event_id}/facts") or []
        except Exception as e:
            logger.warning("Could not load facts for event %s: %s", event_id, e)
            return {}
        return {fact_names.get(int(r["factId"]), str(r["factId"])): r.get("value") for r in rows if "factId" in r}

    def get_appointment(self, calendar_id: int, appointment_id: int) -> Dict[str, Any]:
        res = self.request("GET", f"calendars/{calendar_id}/appointments/{appointment_id}")
        return res.get("appointment") if isinstance(res, dict) and "appointment" in res else res

    def get_event_templates(self) -> List[Dict[str, Any]]:
        return self.request("GET", "eventtemplates") or []

    @staticmethod
    def _clean_appointment_address(addr: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(addr, dict):
            return None

        def _to_float(val: Any) -> Optional[float]:
            if val is None or val == "":
                return None
            try:
                return float(val)
            except (TypeError, ValueError):
                return None

        name = addr.get("name") or addr.get("meetingAt") or None
        street = addr.get("street") or None
        zip_code = addr.get("zip") or addr.get("postalcode") or None
        city = addr.get("city") or None
        if not any((name, street, zip_code, city)):
            return None

        raw_lat = addr.get("latitude") if addr.get("latitude") is not None else addr.get("geoLat")
        raw_lng = addr.get("longitude") if addr.get("longitude") is not None else addr.get("geoLng")
        return {
            "name": name,
            "street": street,
            "addition": addr.get("addition") or None,
            "district": addr.get("district") or None,
            "zip": zip_code,
            "city": city,
            "country": addr.get("country") or None,
            "latitude": _to_float(raw_lat),
            "longitude": _to_float(raw_lng),
        }

    @staticmethod
    def _extract_event_id_from_appointment_payload(payload: Any) -> Optional[str]:
        if not isinstance(payload, dict):
            return None
        candidates = [payload.get("calculatedDates")]
        nested = payload.get("appointment")
        if isinstance(nested, dict):
            candidates.append(nested.get("calculatedDates"))
        for calc_dates in candidates:
            if not isinstance(calc_dates, dict):
                continue
            for val in calc_dates.values():
                if not isinstance(val, dict):
                    continue
                ev = val.get("event")
                if isinstance(ev, dict):
                    eid = ev.get("domainIdentifier") or ev.get("id")
                    if eid is not None and str(eid).strip():
                        return str(eid).strip()
        return None

    def _select_event_template(self, calendar_id: int, title: str, template_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        try:
            templates = self.get_event_templates() or []
        except Exception as e:
            logger.warning("Could not fetch ChurchTools event templates: %s", e)
            return None
        if not templates:
            return None

        cal_templates = [t for t in templates if isinstance(t, dict) and t.get("calendarId") in (None, calendar_id)]
        pool = cal_templates or [t for t in templates if isinstance(t, dict)]
        if not pool:
            return None

        def _matches_name(tpl: Dict[str, Any], target: str) -> bool:
            target_low = target.strip().lower()
            if not target_low:
                return False
            return any(str(tpl.get(k) or "").strip().lower() == target_low for k in ("templateName", "eventName"))

        for candidate_name in (title, template_name or ""):
            if candidate_name:
                for tpl in pool:
                    if _matches_name(tpl, candidate_name):
                        return tpl

        for tpl in pool:
            if tpl.get("id") == 0:
                return tpl
        return pool[0]

    def create_appointment_and_event(self, calendar_id: int, start_iso: str, end_iso: str,
                                    title: str, subtitle: Optional[str] = None,
                                    description: Optional[str] = None,
                                    template_name: Optional[str] = None) -> Dict[str, Any]:
        """Creates an appointment with a linked CT service-planning event when a template is available."""
        payload: Dict[str, Any] = {
            "title": title,
            "subtitle": subtitle or "",
            "description": description or "",
            "startDate": start_iso,
            "endDate": end_iso,
            "allDay": False,
            "isInternal": False
        }
        tpl = self._select_event_template(calendar_id, title, template_name=template_name)
        if tpl and tpl.get("id") is not None:
            tpl_services = [
                {"serviceId": int(s["serviceId"]), "count": int(s["count"])}
                for s in (tpl.get("services") or [])
                if isinstance(s, dict) and s.get("serviceId") is not None and s.get("count") is not None
            ]
            payload["events"] = [{
                "startDate": start_iso,
                "eventTemplateId": int(tpl["id"]),
                "services": tpl_services,
            }]

        res = self.request("POST", f"calendars/{calendar_id}/appointments", json=payload)
        event_id = self._extract_event_id_from_appointment_payload(res)
        if not event_id and isinstance(res, dict):
            appt_id = (
                (res.get("appointment") or {}).get("id")
                or (res.get("base") or {}).get("id")
                or res.get("id")
            )
            if appt_id:
                try:
                    full_appt = self.request("GET", f"calendars/{calendar_id}/appointments/{appt_id}")
                    event_id = self._extract_event_id_from_appointment_payload(full_appt)
                except Exception as e:
                    logger.warning("Could not reload appointment %s to resolve event id: %s", appt_id, e)
                if not event_id and start_iso and len(start_iso) >= 10:
                    try:
                        d_from = date.fromisoformat(start_iso[:10])
                        d_to = (d_from + timedelta(days=2)).isoformat()
                        for ev in self.get_events(d_from.isoformat(), d_to, include_services=False) or []:
                            if str(ev.get("appointmentId")) == str(appt_id) and ev.get("id") is not None:
                                event_id = str(ev["id"])
                                break
                    except Exception as e:
                        logger.warning("Could not query events for appointment %s: %s", appt_id, e)

        if isinstance(res, dict) and event_id:
            res["event_id"] = str(event_id)
        return res

    def update_appointment(self, calendar_id: int, appointment_id: int,
                           title: Optional[str] = None, subtitle: Optional[str] = None,
                           start_iso: Optional[str] = None, end_iso: Optional[str] = None,
                           description: Optional[str] = None, link: Optional[str] = None,
                           address: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        appt = self.get_appointment(calendar_id, appointment_id)
        resolved_start = start_iso if start_iso is not None else appt.get("startDate")
        if end_iso is not None:
            resolved_end = end_iso
        elif start_iso is not None and appt.get("startDate") and appt.get("endDate") and "T" in str(start_iso):
            orig_start = datetime.fromisoformat(str(appt["startDate"]).replace("Z", "+00:00"))
            orig_end = datetime.fromisoformat(str(appt["endDate"]).replace("Z", "+00:00"))
            new_start = datetime.fromisoformat(str(start_iso).replace("Z", "+00:00"))
            duration = orig_end - orig_start
            if duration.total_seconds() <= 0:
                duration = timedelta(hours=1)
            resolved_end = (new_start + duration).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            resolved_end = appt.get("endDate")

        payload: Dict[str, Any] = {
            "title": title if title is not None else appt.get("title", ""),
            "subtitle": subtitle if subtitle is not None else (appt.get("subtitle") or ""),
            "description": description if description is not None else (appt.get("description") or ""),
            "startDate": resolved_start,
            "endDate": resolved_end,
            "allDay": appt.get("allDay", False),
            "isInternal": appt.get("isInternal", False),
            "version": appt.get("version", 1)
        }
        resolved_link = link if link is not None else appt.get("link")
        if resolved_link is not None:
            payload["link"] = resolved_link
        resolved_addr = self._clean_appointment_address(address if address is not None else appt.get("address"))
        if resolved_addr is not None:
            payload["address"] = resolved_addr
        return self.request("PUT", f"calendars/{calendar_id}/appointments/{appointment_id}", json=payload)

    def delete_appointment(self, calendar_id: int, appointment_id: int):
        return self.request("DELETE", f"calendars/{calendar_id}/appointments/{appointment_id}")

    def delete_event(self, event_id: int):
        return self.request("DELETE", f"events/{event_id}")

    def delete_event_and_appointment(self, calendar_id: int, ct_id: int) -> None:
        """Delete a CT event and its non-recurring appointment (or bare appointment if no event exists)."""
        def _is_404(exc: requests.HTTPError) -> bool:
            return exc.response is not None and exc.response.status_code == 404

        ev = None
        try:
            ev = self.get_event(ct_id)
        except requests.HTTPError as e:
            if not _is_404(e):
                raise

        if ev:
            appt_id = ev.get("appointmentId")
            appt = None
            if appt_id:
                try:
                    appt = self.get_appointment(calendar_id, int(appt_id))
                except requests.HTTPError as e:
                    if not _is_404(e):
                        raise
            try:
                self.delete_event(ct_id)
            except requests.HTTPError as e:
                if not _is_404(e):
                    raise
            if appt and not appt.get("repeatId"):
                try:
                    self.delete_appointment(calendar_id, int(appt_id))
                except requests.HTTPError as e:
                    if not _is_404(e):
                        raise
        else:
            appt = None
            try:
                appt = self.get_appointment(calendar_id, ct_id)
            except requests.HTTPError as e:
                if not _is_404(e):
                    raise
            if appt and not appt.get("repeatId"):
                try:
                    self.delete_appointment(calendar_id, ct_id)
                except requests.HTTPError as e:
                    if not _is_404(e):
                        raise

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
