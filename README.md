# StatCan Daily Classifier & Pusher

Fetch the latest updated Statistics Canada tables every day, auto-classify them, and push downloadable data links.

## Features
- Fetch updated tables by date: `getChangedCubeList/{YYYY-MM-DD}`
- Resolve full table download URL: `getFullTableDownloadCSV/{pid}/en`
- Auto classification:
- Official subject code -> subject name
- Custom keyword-based category rules
- Optional webhook push (POST JSON)
- Optional WhatsApp push (Twilio API)
- Generate a daily Markdown digest with grouped download links

## Project Structure
- `src/statcan_digest.py`: main program
- `config.example.json`: configuration template
- `outputs/`: daily digest output directory (generated after running)
- `data/`: metadata cache directory (generated after running)

## Usage
1. Prepare config file:
```bash
cp config.example.json config.json
```

2. Run daily fetch:
```bash
python3 src/statcan_digest.py --date $(date +%F)
```

3. Force refresh metadata cache (recommended for first run):
```bash
python3 src/statcan_digest.py --date $(date +%F) --force-refresh-cache
```

## WhatsApp Push (Twilio)
1. Enable a WhatsApp sender (or Sandbox) in Twilio and get:
- `Account SID`
- `Auth Token`
- `From` number (for example: `whatsapp:+14155238886`)

2. Configure `whatsapp` in `config.json`:
- `enabled`: `true`
- `to`: receiver number (format: `whatsapp:+<country_code><phone_number>`)
- `from`: Twilio WhatsApp sender number
- `twilio_account_sid`: your Account SID
- `twilio_auth_token_env`: env var name for token (default: `TWILIO_AUTH_TOKEN`)
- `max_items`: maximum number of table links to include per WhatsApp message

3. Set environment variable before running:
```bash
export TWILIO_AUTH_TOKEN='your_real_auth_token'
```

4. Run script and it will send WhatsApp automatically:
```bash
python3 src/statcan_digest.py --date $(date +%F)
```

## Scheduling (Every weekday 08:40 America/Toronto)
Use system `cron`:
```bash
crontab -e
```

Add:
```cron
40 8 * * 1-5 cd /Users/russelguo/Documents/New\ project && /usr/bin/python3 src/statcan_digest.py --date $(date +\%F) >> logs/statcan.log 2>&1
```

Notes:
- Statistics Canada indicates data is updated around 08:30 ET on weekdays.
- Running after 08:40 ET is recommended.

## Output
Generated file:
- `outputs/statcan_digest_YYYY-MM-DD.md`

Grouped fields:
- `category`
- `product_id`
- `download_url`

## Official API References
- WDS: <https://www.statcan.gc.ca/en/developers/wds>
- User Guide: <https://www.statcan.gc.ca/en/developers/wds/user-guide>
- Delta File: <https://www.statcan.gc.ca/en/developers/df>
