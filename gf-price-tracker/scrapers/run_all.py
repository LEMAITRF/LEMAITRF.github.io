"""Run every retailer's scraper once and save the raw pages.

Usage (from the repository root):  python -m scrapers.run_all

Raw pages:  data/raw/YYYY-MM-DD/<retailer>/<section>-p<page>.<ext>.gz
Run log:    logs/YYYY-MM-DD.json

Each retailer runs separately, so one failing doesn't stop the others. The script exits with an
error if any retailer failed or any section came back incomplete, so the GitHub Actions run is
marked as failed (and you get an email) while the data that did come through is still saved.
"""

import datetime
import json
import os
import sys
import traceback

from scrapers import asda, sainsburys, waitrose

RETAILERS = {"sainsburys": sainsburys, "waitrose": waitrose, "asda": asda}


def out_dir_for(today, retailer):
    """data/raw/<date>/<retailer>; if that already has files (a second run that day), add the time."""
    path = os.path.join("data", "raw", today, retailer)
    if os.path.isdir(path) and os.listdir(path):
        path += "-" + datetime.datetime.now(datetime.timezone.utc).strftime("%H%M")
    return path


def main():
    now = datetime.datetime.now(datetime.timezone.utc)
    today = now.date().isoformat()
    log = {"date": today, "started_utc": now.isoformat(timespec="seconds"), "retailers": {}}
    all_ok = True

    for name, module in RETAILERS.items():
        print(f"\n=== {name}")
        out_dir = out_dir_for(today, name)
        try:
            summary = module.scrape(out_dir)
            incomplete = [s["section"] for s in summary if not s["complete"]]
            status = "ok" if not incomplete else "incomplete"
            log["retailers"][name] = {"status": status, "out_dir": out_dir,
                                      "incomplete_sections": incomplete, "sections": summary}
            if incomplete:
                all_ok = False
        except Exception as e:
            all_ok = False
            log["retailers"][name] = {"status": "error", "error": repr(e), "traceback": traceback.format_exc()}
            print(f"  ERROR: {e!r}")

    log["finished_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    os.makedirs("logs", exist_ok=True)
    log_path = os.path.join("logs", f"{today}.json")
    if os.path.exists(log_path):
        log_path = log_path.replace(".json", f"-{now.strftime('%H%M')}.json")
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2)

    print("\n=== Summary")
    for name, r in log["retailers"].items():
        extra = r.get("incomplete_sections") or r.get("error") or ""
        print(f"  {name:12} {r['status']:10} {extra}")
    print(f"Log: {log_path}")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
