import requests
from unittest.mock import MagicMock

from ct_client import ChurchToolsClient
from sync.domains.services import ServicesSyncDomain
from sync.state import SyncState


def _http_error(status_code: int) -> requests.HTTPError:
    resp = requests.Response()
    resp.status_code = status_code
    resp.url = "https://example.invalid/api/resource"
    return requests.HTTPError(f"{status_code} error", response=resp)


def test_update_appointment_preserves_address_link_and_shifts_end_date():
    ct = ChurchToolsClient("https://example.invalid", "token")
    existing_appt = {
        "id": 100,
        "title": "Service",
        "subtitle": "Old",
        "description": "Details",
        "startDate": "2026-12-20T09:00:00Z",
        "endDate": "2026-12-20T10:30:00Z",
        "allDay": False,
        "isInternal": False,
        "version": 3,
        "link": "https://example.org/event?id=100",
        "address": {
            "name": "Main Hall",
            "street": "Main St 1",
            "zip": "12345",
            "city": "Exampletown",
            "country": "DE",
            "geoLat": "48.5",
            "geoLng": "8.7",
        },
    }
    captured = {}

    def fake_request(method, endpoint, **kwargs):
        if method == "GET":
            return {"appointment": existing_appt}
        captured["method"] = method
        captured["endpoint"] = endpoint
        captured["json"] = kwargs["json"]
        return {"appointment": existing_appt}

    ct.request = fake_request

    ct.update_appointment(
        calendar_id=2,
        appointment_id=100,
        subtitle="New",
        start_iso="2026-12-20T10:00:00Z",
    )

    assert captured["method"] == "PUT"
    assert captured["endpoint"] == "calendars/2/appointments/100"
    payload = captured["json"]
    assert payload["subtitle"] == "New"
    assert payload["startDate"] == "2026-12-20T10:00:00Z"
    assert payload["endDate"] == "2026-12-20T11:30:00Z"
    assert payload["link"] == "https://example.org/event?id=100"
    assert payload["address"]["name"] == "Main Hall"
    assert payload["address"]["latitude"] == 48.5
    assert payload["address"]["longitude"] == 8.7


def test_create_appointment_and_event_attaches_template_and_extracts_event_id():
    ct = ChurchToolsClient("https://example.invalid", "token")
    ct.get_event_templates = MagicMock(return_value=[
        {
            "id": 0,
            "templateName": "Standard",
            "calendarId": 2,
            "eventName": "Service",
            "services": [{"serviceId": 1, "count": 1}, {"serviceId": 2, "count": 2}],
        }
    ])
    captured = {}

    def fake_request(method, endpoint, **kwargs):
        captured["method"] = method
        captured["endpoint"] = endpoint
        captured["json"] = kwargs["json"]
        return {
            "appointment": {"id": 555001},
            "calculatedDates": {
                "2026-12-27": {
                    "event": {"domainIdentifier": "88", "title": "Service"}
                }
            },
        }

    ct.request = fake_request

    res = ct.create_appointment_and_event(
        calendar_id=2,
        start_iso="2026-12-27T09:00:00Z",
        end_iso="2026-12-27T10:00:00Z",
        title="Service",
        subtitle="Sunday",
        template_name="Standard",
    )

    assert captured["json"]["events"] == [
        {
            "startDate": "2026-12-27T09:00:00Z",
            "eventTemplateId": 0,
            "services": [{"serviceId": 1, "count": 1}, {"serviceId": 2, "count": 2}],
        }
    ]
    assert res["event_id"] == "88"


def test_delete_event_and_appointment_deletes_single_but_keeps_recurring():
    ct = ChurchToolsClient("https://example.invalid", "token")
    ct.get_event = MagicMock(return_value={"id": 42, "appointmentId": 9001})
    ct.get_appointment = MagicMock(return_value={"id": 9001, "repeatId": 0})
    ct.delete_event = MagicMock()
    ct.delete_appointment = MagicMock()

    ct.delete_event_and_appointment(2, 42)
    ct.delete_event.assert_called_once_with(42)
    ct.delete_appointment.assert_called_once_with(2, 9001)

    ct.get_event = MagicMock(return_value={"id": 43, "appointmentId": 9002})
    ct.get_appointment = MagicMock(return_value={"id": 9002, "repeatId": 5})
    ct.delete_event = MagicMock()
    ct.delete_appointment = MagicMock()

    ct.delete_event_and_appointment(2, 43)
    ct.delete_event.assert_called_once_with(43)
    ct.delete_appointment.assert_not_called()


def _make_domain(tmp_path, ct, wt, delete_mode="both", missing_runs_before_delete=1):
    state = SyncState(str(tmp_path / "sync.sqlite"))
    cfg = {
        "churchtools": {"calendar": "Services", "sync_timezone": "Europe/Berlin"},
        "default_template": "Standard",
        "sync": {
            "delete_mode": delete_mode,
            "missing_runs_before_delete": missing_runs_before_delete,
            "max_deletes_per_run": 3,
        },
    }
    return ServicesSyncDomain(ct, wt, state, cfg), state


def test_services_sync_deletes_ct_event_and_appt_when_wt_404(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNC_DELETE_MODE", raising=False)
    ct = MagicMock()
    wt = MagicMock()
    ct.get_calendar_id_by_name.return_value = 2
    ct.get_events.return_value = [
        {
            "id": 75,
            "appointmentId": 3001,
            "calendar": {"domainIdentifier": "2"},
            "startDate": "2026-12-20T09:00:00Z",
            "name": "Service",
            "meta": {"modifiedDate": "2026-12-19T10:00:00Z"},
        }
    ]
    ct.get_appointment.return_value = {"title": "Service", "subtitle": "Test"}
    wt.get.side_effect = lambda endpoint, params=None: (
        [{"id": "type-1", "name": "Service"}]
        if endpoint == "meta/service-types"
        else {"response": {"docs": []}}
    )
    wt.get_firestore_document.side_effect = _http_error(404)

    domain, state = _make_domain(tmp_path, ct, wt)
    state.upsert_link("service", "75", "wt-gone", "h1", "h2", "", "")

    res = domain.sync("2026-12-19", "2027-02-17", dry_run=False)
    assert res["deleted_in_ct"] == [{"ct_id": "75", "name": "Test"}]
    ct.delete_event_and_appointment.assert_called_once_with(2, 75)
    assert state.get_links("service", active_only=True) == []


def test_services_sync_does_not_delete_when_missing_only_from_window(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNC_DELETE_MODE", raising=False)
    ct = MagicMock()
    wt = MagicMock()
    ct.get_calendar_id_by_name.return_value = 2
    ct.get_events.return_value = [
        {
            "id": 76,
            "appointmentId": 3002,
            "calendar": {"domainIdentifier": "2"},
            "startDate": "2026-12-20T09:00:00Z",
            "name": "Service",
        }
    ]
    ct.get_appointment.return_value = {"title": "Service", "subtitle": "Future"}
    wt.get.side_effect = lambda endpoint, params=None: (
        [{"id": "type-1", "name": "Service"}]
        if endpoint == "meta/service-types"
        else {"response": {"docs": []}}
    )
    # Direct Firestore GET succeeds -> still exists outside query window
    wt.get_firestore_document.return_value = {"name": "cuelists/wt-still-there"}

    domain, state = _make_domain(tmp_path, ct, wt)
    state.upsert_link("service", "76", "wt-still-there", "h1", "h2", "", "")

    res = domain.sync("2026-12-19", "2027-02-17", dry_run=False)
    assert res["deleted_in_ct"] == []
    ct.delete_event_and_appointment.assert_not_called()
    assert len(state.get_links("service", active_only=True)) == 1


def test_services_sync_marks_dead_link_deleted_when_both_404(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNC_DELETE_MODE", raising=False)
    ct = MagicMock()
    wt = MagicMock()
    ct.get_calendar_id_by_name.return_value = 2
    ct.get_events.return_value = []
    ct.get_event.side_effect = _http_error(404)
    ct.get_appointment.side_effect = _http_error(404)
    wt.get.side_effect = lambda endpoint, params=None: (
        [{"id": "type-1", "name": "Service"}]
        if endpoint == "meta/service-types"
        else {"response": {"docs": []}}
    )
    wt.get_firestore_document.side_effect = _http_error(404)

    domain, state = _make_domain(tmp_path, ct, wt)
    state.upsert_link("service", "999999", "wt-both-gone", "h1", "h2", "", "")

    domain.sync("2026-12-19", "2027-02-17", dry_run=False)
    assert state.get_links("service", active_only=True) == []


def test_services_sync_created_in_wt_stores_hash_preventing_bogus_update(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNC_DELETE_MODE", raising=False)
    ct = MagicMock()
    wt = MagicMock()
    ct.get_calendar_id_by_name.return_value = 2
    ct.get_events.return_value = [
        {
            "id": 90,
            "appointmentId": 4001,
            "calendar": {"domainIdentifier": "2"},
            "startDate": "2026-12-27T09:00:00Z",
            "name": "Service",
            "meta": {"modifiedDate": "2026-12-19T10:00:00Z"},
        }
    ]
    ct.get_appointment.return_value = {
        "title": "Service",
        "subtitle": "Sunday Special",
        "description": "",
    }
    wt.create_service.return_value = {"id": "wt-new-1", "mod": "2026-12-19T10:00:05Z"}
    wt_docs = []

    def fake_wt_get(endpoint, params=None):
        if endpoint == "meta/service-types":
            return [{"id": "type-1", "name": "Service"}]
        return {"response": {"docs": wt_docs}}

    wt.get.side_effect = fake_wt_get

    domain, state = _make_domain(tmp_path, ct, wt)
    res1 = domain.sync("2026-12-19", "2027-02-17", dry_run=False)
    assert len(res1["created_in_wt"]) == 1

    # Simulate the newly created WT service showing up on the next sync
    wt_docs.append({
        "id": "wt-new-1",
        "type": "type-1",
        "name": "Sunday Special",
        "times": ["2026-12-27T10:00:00"],
        "mod": "2026-12-19T10:00:05Z",
        "archived": False,
    })
    res2 = domain.sync("2026-12-19", "2027-02-17", dry_run=False)
    assert res2["updated_in_ct"] == []
    assert res2["updated_in_wt"] == []
    assert res2["skipped"] == 1
    ct.update_appointment.assert_not_called()
