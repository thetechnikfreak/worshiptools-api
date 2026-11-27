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

cals = {1: "Sonstige Veranstaltung", 2: "Gottesdienst", 3: "Jugend", 17: "Schulferien BW", 23: "Feiertage"}

all_appts = []
for cid, cname in cals.items():
    try:
        appts = ct.request("GET", f"calendars/{cid}/appointments?from=2026-10-01&to=2027-02-01") or []
        for a in appts:
            base = a.get('appointment', {}).get('base', {}) or a.get('base', {}) or a
            aid = base.get('id')
            title = base.get('title')
            s_date = base.get('startDate')
            e_date = base.get('endDate')
            all_appts.append({
                'cal_id': cid,
                'cal_name': cname,
                'id': aid,
                'title': title,
                'start': s_date,
                'end': e_date,
            })
    except Exception as e:
        print(f"Error on cal {cid}: {e}")

print(f"Total appointments fetched: {len(all_appts)}")

# Group by (cal_id, start, end, title)
grouped = defaultdict(list)
for a in all_appts:
    grouped[(a['cal_id'], a['start'], a['end'], a['title'])].append(a)

duplicates = {k: v for k, v in grouped.items() if len(v) > 1}
print(f"\nExact duplicate clusters: {len(duplicates)}")
for (cid, start, end, title), items in duplicates.items():
    print(f"\nCalendar {cid} ({items[0]['cal_name']}): '{title}' at {start} - {end}")
    print(f"  Count: {len(items)}")
    print(f"  IDs: {[it['id'] for it in items]}")

# Also check same title & date across different cal or same cal with different hours
fuzzy_grouped = defaultdict(list)
for a in all_appts:
    fuzzy_grouped[(a['start'][:10], a['title'])].append(a)

fuzzy_dups = {k: v for k, v in fuzzy_grouped.items() if len(v) > 1 and k not in [(x[1][:10], x[3]) for x in duplicates.keys()]}
print(f"\nFuzzy / cross-calendar duplicate clusters (same date & title): {len(fuzzy_dups)}")
for (dt, title), items in fuzzy_dups.items():
    print(f"\nDate {dt}: '{title}'")
    for it in items:
        print(f"  Cal {it['cal_id']} ({it['cal_name']}) | ID {it['id']} | {it['start']} - {it['end']}")
