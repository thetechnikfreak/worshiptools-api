import os
import sys
import time
os.environ.pop('SSLKEYLOGFILE', None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
from ct_client import ChurchToolsClient
import requests

load_dotenv()
ct = ChurchToolsClient(os.getenv('CT_URL'), os.getenv('CT_TOKEN'))

def cleanup():
    appts = ct.request("GET", "calendars/2/appointments?from=2026-11-01&to=2026-11-30") or []
    
    tieringen_ids = []
    konzert_ids = []
    
    for a in appts:
        base = a.get('appointment', {}).get('base', {}) or a.get('base', {}) or a
        aid = base.get('id')
        title = base.get('title')
        sub = base.get('subtitle')
        start = base.get('startDate')
        
        if title == "Gottesdienst" and sub == "Konfi WE Tieringen" and start == "2026-11-20T08:00:00Z":
            tieringen_ids.append(aid)
        elif title == "Sonstige Veranstaltung" and sub == "Konzert" and start == "2026-11-22T16:00:00Z":
            konzert_ids.append(aid)
            
    tieringen_ids.sort()
    konzert_ids.sort()
    
    print(f"Remaining appointments for 'Konfi WE Tieringen': {len(tieringen_ids)}")
    print(f"Remaining appointments for 'Konzert': {len(konzert_ids)}")
    
    keep_tieringen = tieringen_ids[0] if tieringen_ids else None
    delete_tieringen = tieringen_ids[1:]
    
    keep_konzert = konzert_ids[0] if konzert_ids else None
    delete_konzert = konzert_ids[1:]
    
    to_delete = delete_tieringen + delete_konzert
    total = len(to_delete)
    if total == 0:
        print("No duplicates remaining! Everything is clean.")
        return
        
    print(f"Deleting remaining {total} duplicates with rate-limit handling...")
    
    deleted = 0
    errors = 0
    for i, aid in enumerate(to_delete, 1):
        attempts = 0
        while attempts < 5:
            attempts += 1
            try:
                ct.delete_appointment(2, aid)
                deleted += 1
                break
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 429:
                    # Rate limit hit: sleep and retry
                    time.sleep(1.5 * attempts)
                elif e.response is not None and e.response.status_code == 404:
                    # Already gone
                    deleted += 1
                    break
                else:
                    if attempts >= 5:
                        errors += 1
                        print(f"Failed to delete {aid}: {e}")
                    time.sleep(0.5)
            except Exception as e:
                if attempts >= 5:
                    errors += 1
                    print(f"Error {aid}: {e}")
                time.sleep(0.5)
                
        time.sleep(0.05)
        if i % 100 == 0 or i == total:
            print(f"Progress: {i}/{total} ({deleted} deleted, {errors} errors)")
            
    print(f"\nCleanup complete: {deleted} deleted, {errors} errors.")

if __name__ == "__main__":
    cleanup()
