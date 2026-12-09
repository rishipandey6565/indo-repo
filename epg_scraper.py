import os
import gzip
import json
import logging
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo
import re
import io
import time as time_module

# --- Configuration ---
EPG_URLS = [
    "https://epgshare01.online/epgshare01/epg_ripper_ID1.xml.gz",
    "https://iptv-epg.org/files/epg-id.xml",
]

CHANNEL_FILE = "channel.txt"
LOG_FILE = "scrape.log"
OUTPUT_DIR = "schedule" # Changed: Single output directory
TIMEZONE = "Asia/Jakarta"

# Setup Logging
logging.basicConfig(
    filename=LOG_FILE,
    filemode='w',
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

def sanitize_filename(name):
    name = name.strip().replace(" ", "-")
    return re.sub(r'[^a-zA-Z0-9\-]', '', name)

def generate_show_logo(show_name):
    """
    Generate a placehold.co logo URL from show name.
    Example: "Game Of Throne" -> "https://placehold.co/100x100/dc2626/ffffff?text=GOT"
    """
    words = show_name.strip().split()
    initials = ''.join([word[0].upper() for word in words if word])
    initials = initials[:5]
    logo_url = f"https://placehold.co/100x100/dc2626/ffffff?text={initials}"
    return logo_url

def parse_epg_timestamp(ts_str):
    try:
        return datetime.strptime(ts_str, "%Y%m%d%H%M%S %z")
    except ValueError as e:
        logging.error(f"Failed to parse timestamp {ts_str}: {e}")
        return None

def load_target_channels():
    targets = {}
    if not os.path.exists(CHANNEL_FILE):
        return targets
    try:
        with open(CHANNEL_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split(',')
                if len(parts) >= 2:
                    targets[parts[0].strip()] = parts[1].strip()
    except Exception as e:
        logging.error(f"Error reading channel file: {e}")
    return targets

def normalize_channel_id(channel_id):
    return re.sub(r'[^a-z0-9]', '', channel_id.lower())


def extract_episode_from_title(title, current_episode):
    if current_episode:
        return title, current_episode

    # Match patterns like "Oshi No Ko S2, Ep 14" or "Show Name S1 Ep. 5"
    s_ep_match = re.search(r'^(.*?)[\s,\-]+(S\d+[\s,]+Eps?\.?\s*\d+)$', title, re.IGNORECASE)
    if s_ep_match:
        clean_title = s_ep_match.group(1).strip(" ,-")
        new_episode = s_ep_match.group(2).strip()
        return clean_title, new_episode

    match = re.search(r'^(.*?)[\s\-]+(Eps\.?\s*(\d+))$', title, re.IGNORECASE)
    if match:
        clean_title = match.group(1).strip()
        new_episode = f"Eps -{match.group(3)}"
        return clean_title, new_episode

    # Match standalone "Ep 14" / "Ep. 14"
    ep_match = re.search(r'^(.*?)[\s,\-]+(Ep\.?\s*\d+)$', title, re.IGNORECASE)
    if ep_match:
        clean_title = ep_match.group(1).strip(" ,-")
        new_episode = ep_match.group(2).strip()
        return clean_title, new_episode

    return title, ""


def fetch_epg_root(url, retries=3):
    """Fetch an EPG XML or .xml.gz URL and return its parsed XML root."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; EPGScraper/1.0)"}
    last_error = None

    for attempt in range(1, retries + 1):
        try:
            response = requests.get(url, headers=headers, timeout=60)
            response.raise_for_status()
            content = response.content

            if url.lower().endswith(".gz") or content[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(content)) as gz:
                    content = gz.read()

            return ET.fromstring(content)
        except Exception as e:
            last_error = e
            logging.warning(f"Attempt {attempt}/{retries} failed for {url}: {e}")
            if attempt < retries:
                time_module.sleep(2 * attempt)

    raise last_error

def main():
    logging.info("Starting EPG Scrape run.")
    
    target_channels = load_target_channels()
    if not target_channels:
        logging.warning("No target channels found. Exiting.")
        return

    tz = ZoneInfo(TIMEZONE)
    now_local = datetime.now(tz)
    
    today_date = now_local.date()

    target_days = {}
    for offset in range(7):
        day_date = today_date + timedelta(days=offset)
        day_key = str(day_date)
        target_days[day_key] = {
            "date_obj": day_date,
            "start": datetime.combine(day_date, time.min).replace(tzinfo=tz),
            "end": datetime.combine(day_date, time.max).replace(tzinfo=tz),
            "data": {}
        }

    for day_key in target_days:
        for cid in target_channels:
            target_days[day_key]["data"][cid] = []

    norm_to_cid = {}
    for cid in target_channels:
        norm_to_cid.setdefault(normalize_channel_id(cid), cid)

    missing_channels = set(target_channels.keys())

    for url in EPG_URLS:
        if not missing_channels:
            logging.info("All target channels populated. Skipping remaining sources.")
            break

        logging.info(f"Fetching {url} for {len(missing_channels)} channel(s)...")
        try:
            root = fetch_epg_root(url)
            matched_in_source = set()

            for programme in root.findall('programme'):
                raw_channel_id = programme.get('channel') or ""
                if raw_channel_id in target_channels:
                    channel_id = raw_channel_id
                else:
                    channel_id = norm_to_cid.get(normalize_channel_id(raw_channel_id))

                if not channel_id or channel_id not in missing_channels:
                    continue

                start_raw = programme.get('start')
                stop_raw = programme.get('stop')
                start_dt = parse_epg_timestamp(start_raw)
                stop_dt = parse_epg_timestamp(stop_raw)

                if not start_dt or not stop_dt:
                    continue

                start_local = start_dt.astimezone(tz)
                stop_local = stop_dt.astimezone(tz)

                for day_key, day_info in target_days.items():
                    day_start = day_info["start"]
                    day_end = day_info["end"]

                    if start_local < day_end and stop_local > day_start:
                        
                        # --- Extraction & Cleaning Logic ---
                        title_el = programme.find("title")
                        title_text = title_el.text.strip() if title_el is not None and title_el.text else "Unknown Title"
                        if title_text.lower() == "no data":
                            continue
                        ep_el = programme.find("episode-num")
                        episode_text = ep_el.text if ep_el is not None and ep_el.text else ""
                        
                        final_title, final_episode = extract_episode_from_title(title_text, episode_text)
                        show_logo = generate_show_logo(final_title)
                        
                        # --- Clamping Logic ---
                        if start_local < day_start:
                            display_start = "00:00:00"
                        else:
                            display_start = start_local.strftime("%H:%M:%S")

                        display_end = stop_local.strftime("%H:%M:%S")

                        entry = {
                            "show_name": final_title,
                            "show_logo": show_logo,
                            "start_time": display_start,
                            "end_time": display_end,
                            "episode_number": final_episode
                        }
                        
                        target_days[day_key]["data"][channel_id].append(entry)
                        matched_in_source.add(channel_id)

            missing_channels -= matched_in_source
            logging.info(f"Matched {len(matched_in_source)} channel(s) from {url}. Remaining missing: {len(missing_channels)}")

        except Exception as e:
            logging.error(f"Failed to process {url}: {e}")

    # --- Write Files Logic ---
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for cid, c_name in target_channels.items():
        channel_schedule = {}
        for day_key, day_info in target_days.items():
            programs = day_info["data"].get(cid, [])
            if not programs:
                continue
            programs.sort(key=lambda x: x["start_time"])
            channel_schedule[day_key] = {
                "date": day_key,
                "programs": programs
            }

        # Skip writing the file if the channel has absolutely no data for any day
        if not channel_schedule:
            continue

        file_name = f"{sanitize_filename(c_name)}.json"
        file_path = os.path.join(OUTPUT_DIR, file_name)

        output_json = {
            "channel_name": c_name,
            "schedule": channel_schedule
        }

        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(output_json, f, indent=2, ensure_ascii=False)
    
    logging.info("Scrape finished.")

if __name__ == "__main__":
    main()
