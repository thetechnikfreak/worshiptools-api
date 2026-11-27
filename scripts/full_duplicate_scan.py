import os
import sys
os.environ.pop('SSLKEYLOGFILE', None)
from collections import defaultdict
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
from ct_client import ChurchToolsClient

load_dotenv()
ct = ChurchToolsClient(os.getenv('CT_URL'), os.getenv('CT_TOKEN'))

cals = {1: "Sonstige Veranstaltung", 2: "Gottesdienst", 3: "Jugend", 17: "Schulferien BW", 23: "Feiertage"}

all_appts = []
for cid, cname in cals.items():
    try:
        appts = ct.request("GET", f"calendars/{cid}/appointments?from=2026-01-01&to=2027-12-31") or []
        for a in appts:
            base = a.get('appointment', {}).get('base', {}) or a.get('base', {}) or a
            aid = base.get('id')
            title = base.get('title')
            subtitle = base.get('subtitle')
            s_date = base.get('startDate')
            e_date = base.get('endDate')
            all_appts.append({
                'cal_id': cid,
                'cal_name': cname,
                'id': aid,
                'title': title,
                'subtitle': subtitle,
                'start': s_date,
                'end': e_date,
            })
    except Exception as e:
        print(f"Error on cal {cid}: {e}")

print(f"Total appointments fetched (2026-2027): {len(all_appts)}")

# Group by (cal_id, start, end, title, subtitle)
grouped = defaultdict(list)
for a in all_appts:
    grouped[(a['cal_id'], a['start'], a['end'], a['title'], a['subtitle'])].append(a)

duplicates = {k: v for k, v in grouped.items() if len(v) > 1}
print(f"\nExact duplicate clusters: {len(duplicates)}")
for (cid, start, end, title, subtitle), items in duplicates.items():
    print(f"\nCalendar {cid} ({items[0]['cal_name']}): '{title}' (Subtitle: '{subtitle}') at {start} - {end}")
    print(f"  Count: {len(items)}")
    print(f"  First 5 IDs: {[it['id'] for it in items[:5]]}")
    print(f"  Last 5 IDs: {[it['id'] for it in items[-5:]]}")

# Cross check: Any duplicate ChurchTools events?
print("\n--- Checking ChurchTools Events (churchservice) ---")
events = ct.get_events('2026-01-01', '2027-12-31')
print(f"Total CT events: {len(events)}")
ev_grouped = defaultdict(list)
for ev in events:
    ev_grouped[(ev.get('startDate'), ev.get('name'))].append(ev)

ev_dups = {k: v for k, v in ev_grouped.items() if len(v) > 1}
print(f"Duplicate CT event clusters: {len(ev_dups)}")
for (start, name), items in ev_dups.items():
    print(f"\nEvent '{name}' at {start}: {len(items)} duplicates:")
    for it in items:
        print(f"  Event ID: {it.get('id')} | Appt ID: {it.get('appointmentId')}")

# Check any other duplicates (same date & similar title)
print("\n--- Checking Similar Appointments (same date, different ID) ---")
day_title_grouped = defaultdict(list)
for a in all_appts:
    day_title_grouped[(a['start'][:10], (a['title'] or '').strip().lower())].append(a)

for (dt, title), items in sorted(day_title_grouped.items()):
    if len(items) > 1:
        cids = set(it['cal_id'] for it in items)
        if len(items) != len(duplicates.get((items[0]['cal_id'], items[0]['start'], items[0]['end'], items[0]['title'], items[0]['subtitle']), [])):
            print(f"Date {dt} | Title '{title}' | {len(items)} items across cals {cids}")
            for it in items:
                print(f"  ID {it['id']} | Cal {it['cal_id']} | Subtitle: {it['subtitle']} | {it['start']} - {it['end']}")
