import os
import sys
os.environ.pop('SSLKEYLOGFILE', None)
import json
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
from ct_client import ChurchToolsClient

load_dotenv()
ct = ChurchToolsClient(os.getenv('CT_URL'), os.getenv('CT_TOKEN'))

# Known calendars and probe others
known_cals = {1: "Sonstige Veranstaltung", 2: "Gottesdienst", 3: "Jugend", 17: "Schulferien BW"}

for cid in range(1, 25):
    if cid not in known_cals:
        try:
            res = ct.request("GET", f"calendars/{cid}/appointments?from=2026-10-01&to=2026-10-05")
            if res is not None:
                known_cals[cid] = f"Calendar {cid}"
        except Exception:
            pass

print("Discovered calendars:", known_cals)

all_appts = []
for cid, cname in known_cals.items():
    try:
        appts = ct.request("GET", f"calendars/{cid}/appointments?from=2026-10-01&to=2027-02-01") or []
    except Exception as e:
        print(f"Error fetching calendar {cid}: {e}")
        continue
    if appts:
        print(f"\n=== Kalender: {cname} (ID {cid}) [{len(appts)} Termine] ===")
        for a in appts:
            base = a.get('appointment', {}).get('base', {}) or a.get('base', {}) or a
            aid = base.get('id')
            title = base.get('title')
            s_date = base.get('startDate')
            e_date = base.get('endDate')
            bookings = a.get('appointment', {}).get('bookings', []) or a.get('bookings', [])
            addr = base.get('address') or {}
            room = addr.get('name') or addr.get('meetingAt') or "Kein Raum"
            print(f"  Appt ID: {aid} | Title: '{title}' | {s_date} -> {e_date} | Room: {room} | Bookings: {len(bookings)}")
            all_appts.append({
                'cal_id': cid,
                'cal_name': cname,
                'id': aid,
                'title': title,
                'start': s_date,
                'end': e_date,
                'room': room,
                'bookings': bookings,
                'raw': a
            })

# Also fetch events
print("\n=== ChurchTools Events (churchservice) ===")
try:
    events = ct.get_events('2026-10-01', '2027-02-01')
    print(f"Total events found: {len(events)}")
    for ev in events:
        print(f"  Event ID: {ev.get('id')} | Name: '{ev.get('name')}' | Start: {ev.get('startDate')} | ApptId: {ev.get('appointmentId')}")
except Exception as e:
    print(f"Error fetching events: {e}")
    events = []

print("\n================ DUPLIKAT-ANALYSE ================")
# 1. Exact title & date match in appointments
by_title_date = defaultdict(list)
for a in all_appts:
    norm_title = (a['title'] or '').strip().lower()
    start_day = (a['start'] or '')[:10]
    by_title_date[(start_day, norm_title)].append(a)

duplicates_found = False
for (day, title), items in sorted(by_title_date.items()):
    if len(items) > 1:
        duplicates_found = True
        print(f"\n[DUPLIKAT nach Titel & Tag] Datum: {day} | Titel: '{items[0]['title']}':")
        for it in items:
            print(f"  -> ID: {it['id']} | Cal: {it['cal_name']} ({it['cal_id']}) | Zeit: {it['start']} bis {it['end']}")

# 2. Same day appointments across calendars (potential duplicates with slight naming differences)
by_day = defaultdict(list)
for a in all_appts:
    day = (a['start'] or '')[:10]
    by_day[day].append(a)

print("\n=== Alle Tage mit mehr als 1 Termin (zur Prüfung auf Namensabweichungen) ===")
for day, items in sorted(by_day.items()):
    if len(items) > 1:
        print(f"\nTag: {day} ({len(items)} Termine):")
        for it in items:
            print(f"  - ID: {it['id']} | Cal {it['cal_id']} ({it['cal_name']}): '{it['title']}' | {it['start']} - {it['end']}")

# 3. Duplicate ChurchTools Events
by_event_day = defaultdict(list)
for ev in events:
    day = (ev.get('startDate') or '')[:10]
    norm_name = (ev.get('name') or '').strip().lower()
    by_event_day[(day, norm_name)].append(ev)

for (day, name), ev_items in sorted(by_event_day.items()):
    if len(ev_items) > 1:
        print(f"\n[DUPLIKAT EVENTS] Datum: {day} | Name: '{name}':")
        for it in ev_items:
            print(f"  -> Event ID: {it.get('id')} | ApptId: {it.get('appointmentId')} | Start: {it.get('startDate')}")
