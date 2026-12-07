# Pokémon restock monitor

Checks UK retailers for Elite Trainer Boxes, Booster Bundles and Booster Boxes.
When one comes in stock, it sends you a Telegram message. Each item alerts once
per restock, so it won't spam you while the item stays in stock.

## Running on GitHub (works with your laptop off)

`.github/workflows/restock.yml` runs a check every 5 minutes on GitHub's servers.
It reads the Telegram details from two repository secrets:
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (Settings → Secrets and variables → Actions).
Never put the real token in `config.json` in this repo: the repo is public.

- Run a check by hand: Actions tab → "Restock check" → "Run workflow".
- GitHub pauses scheduled workflows after 60 days with no commits to the repo.
  It emails you first; click "Enable workflow" in the Actions tab to resume.

## Running on your own PC

### 1. Set up your Telegram bot (about 2 minutes)

1. In Telegram, search for **@BotFather** (the one with the blue tick) and open it.
2. Send `/newbot`. Pick a display name, then a username ending in `bot`
   (for example `my_pokemon_restock_bot`).
3. BotFather replies with a **token** that looks like `123456789:AAH...`.
   Open `config.json` and paste it in place of `PASTE_YOUR_BOT_TOKEN_HERE`. Save the file.
   Keep the token private: anyone who has it can control your bot.
4. Open your new bot in Telegram (BotFather gives you a link), press **Start**,
   and send it any message, e.g. "hi".
5. In PowerShell, in this folder, run:
   ```
   python monitor.py --chat-id
   ```
   Copy the number it prints into `config.json` in place of `PASTE_YOUR_CHAT_ID_HERE`.
6. Test it:
   ```
   python monitor.py --test
   ```
   A test message should arrive in Telegram.

### 2. Run it

```
python monitor.py
```

Leave that window open. It checks every ~3 minutes (`check_every_seconds` in
`config.json`). Press Ctrl+C to stop it. Your PC must be on and awake for it to work.

- `python monitor.py --once` runs a single check and shows what it found.
- `monitor.log` records every check result and alert.

## Which sites actually work

From this PC, as of 7 Dec 2026:

| Site | Status |
|---|---|
| John Lewis | Working |
| Waterstones | Working (it rarely stocks TCG products) |
| Pokémon Center UK | Blocked: refuses automated requests (HTTP 403) |
| Smyths Toys | Blocked: bot-check page |
| The Entertainer | Blocked: HTTP 403 |
| Argos | Blocked: HTTP 403 |
| Sports Direct | Blocked: no response |
| WHSmith | Blocked: no response |

The monitor keeps trying the blocked sites. It logs if any of them start
responding and will alert from them if they do. For those six sites, use each
retailer's own "email me when back in stock" button on the product page.

## Changing what it looks for

In `config.json`:
- `product_types`: words a product name must contain (any one).
- `exclude_if_contains`: words that rule a product out (sleeves, storage cases, etc.).
- `search_urls` for each site: add more searches, e.g. a specific set name.
