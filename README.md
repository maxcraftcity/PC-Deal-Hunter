# PC Deal Hunter

A Mac app that finds the cheapest way to a 4K gaming PC on eBay: a build from parts or a prebuilt, whichever is the better deal.
You set a budget and what you need. The app searches eBay through its official API, screens out risky listings, works out the
cheapest compatible build for every graphics card that's fast enough, compares them with prebuilts, and shows the best value, the
cheapest and the fastest. It can also watch prices, check on its own, and send alerts to your Mac and your iPhone.

![The Best deals tab](docs/screenshots/best-deals.png)

<sub>All screenshots use made-up demo data.</sub>

## Features
- **Best deals**: one button compares parts builds and prebuilts, then shows the best value, cheapest and fastest choices, the
  price with every graphics card, full parts lists, and near misses.
- **Parts** and **Prebuilts**: search eBay for anything. Click a result to open it on eBay.
- **Store deals**: leads from other stores (Best Buy, Newegg, Amazon, Micro Center, B&H and more), from deal-site RSS feeds and your
  own price-alert emails. They're leads only and never used in builds.
- **Watchlist**: watch a part for a target price, and save listings or store deals to see when their price changes or they end.
- **Price history**: the lowest price of every part model the app sees, once a day for a year, with a small chart and a badge
  for a 30-day low.
- **Notifications**: a pop-up when a watch reaches your price, a saved listing changes, or the best build gets cheaper.
- **Automatic checks**: every 2 to 12 hours, even when the app is closed.
- **Export**: copy a build as text or as a table for Reddit or Discord, save it as a CSV, or look it up part by part on PCPartPicker.
- **iPhone app**: the same results and alerts on your phone, privately through Tailscale. It's a Home Screen web app, so there's
  no App Store.

| Parts | Prebuilts | Store deals |
|---|---|---|
| ![Parts](docs/screenshots/parts.png) | ![Prebuilts](docs/screenshots/prebuilts.png) | ![Store deals](docs/screenshots/store-deals.png) |

| Watchlist | Settings | iPhone |
|---|---|---|
| ![Watchlist](docs/screenshots/watchlist.png) | ![Settings](docs/screenshots/settings.png) | ![iPhone app](docs/screenshots/iphone.png) |

## Requirements
- A Mac with macOS 13 or later.
- Python 3.11 or later. Check with `python3 --version`. If it's older, install Python from [python.org](https://www.python.org/downloads/macos/) or Homebrew.
- The Xcode Command Line Tools, for `swiftc`, which draws the app icon. Install them with `xcode-select --install`.
- A free eBay developer account (step 3 below).
- Optional: [Tailscale](https://tailscale.com), free for personal use, for the iPhone app.

## Setup
1. Get the code:
   ```bash
   git clone https://github.com/maxcraftcity/PC-Deal-Hunter.git
   cd PC-Deal-Hunter
   ```
2. Build and install the app:
   ```bash
   ./build_app.sh --install
   ```
   The first time takes a few minutes. It makes a Python environment in `.venv`, runs the tests, builds **PC Deal Hunter.app**,
   puts it in `/Applications` and opens it. The app isn't notarized by Apple, which is why you build it yourself: an app built on
   your own Mac opens without warnings.
3. Get your eBay keys (free):
   1. Go to [developer.ebay.com](https://developer.ebay.com) and sign in with your eBay account, or join.
   2. Open **Application Keys**.
   3. Create a **Production** keyset: type a name for your app (anything, like "PC Deal Hunter") and click **Create a keyset**.
      eBay may ask you to confirm your contact details first.
   4. eBay only turns on a Production keyset after you deal with **Marketplace Account Deletion** notifications. Click
      **Notifications** next to the Production App ID, then either subscribe (you need a public web address that answers eBay's
      notices) or opt out (eBay calls this an exemption). Pick the one that's true for you. This app has no server for eBay to
      send notices to.
   5. Copy the Production **App ID** (also called Client ID) and **Cert ID** (also called Client Secret).
4. In the app, open **Settings**. Under **eBay keys**, paste the App ID and the Cert ID, then click **Save and test**. The app tests
   them before saving them.
5. Still in Settings, enter your **ZIP code** (the app starts with 10001, an example), check the budget, and click **Save**.
6. Open **Best deals** and click **Find the best deals**. A comparison takes a few minutes.

eBay allows 5,000 lookups a day. A comparison uses a few hundred. Settings shows how many are left today.

**To update later**, run `git pull` and then `./build_app.sh --install` again. Your keys, settings and results stay where they are.

## Optional setups

### Alert inbox (more stores in Store deals)
The app can read price-alert emails from PCPartPicker (Amazon, Best Buy, Newegg, B&H and more), Slickdeals, DealNews and
camelcamelcamel, from a mailbox you make just for alerts. It only reads it, and never sends, moves or deletes anything.
1. Make a new Gmail address just for alerts.
2. In that Google account, turn on 2-Step Verification (Security), then make an app password (search "App passwords" in the account settings).
3. In the app: Settings > **Alert inbox**. Enter the address and the app password, then click **Save and test**.
4. Sign up for alerts with that address:
   - **PCPartPicker**: make an account, open a part's page, and set a price alert.
   - **Slickdeals**: Deal Alerts, with the notification set to Email and Instant. One keyword per alert, like `rx 9070 xt`.
   - **camelcamelcamel** (Amazon only): paste an Amazon link and set a desired price.
5. Open **Store deals**. Alerts from the last 14 days show up with the store and the price.

iCloud Mail works too, with an app-specific password from account.apple.com. Outlook.com doesn't, because it needs a Microsoft sign-in.

### Notifications
1. Settings > **Notifications**: turn on **Pop-up notifications**. macOS asks once. Click **Allow**.
2. Pick what to be told about: a watch reaching your price, a saved listing changing, or the best build getting cheaper.
3. Optional: **Quiet hours** (11 PM to 8 AM) holds alerts in the Watchlist instead.
4. Click **Send a test notification**. If nothing shows up, check System Settings > Notifications > PC Deal Hunter.

Notifications come from automatic checks. Checks you run yourself show their results in the app.

### Automatic checks
1. Settings > **Check automatically**: pick how often, from every 2 hours to every 12 hours.
2. Pick what to check: watches and saved listings, store deals, or the full Best deals comparison (about 300 eBay lookups each time).
3. Click **Save**.

Checks run even when the app is closed, never while it's searching, and always leave 1,000 of the day's eBay lookups for you.
They need the installed app (from `./build_app.sh --install`), not a copy run from somewhere else.

### iPhone app
The iPhone app is a second screen for the Mac app: the same results, searches, Watchlist, store deals and export, plus alerts as
notifications. The Mac does every search and keeps all the data. The phone reaches it through your own private Tailscale network,
from anywhere, even on cell data.
1. Install Tailscale on the Mac ([download](https://tailscale.com/download/mac)) and on the iPhone (App Store). Sign in to both with the same account.
2. In the Tailscale admin console's [DNS page](https://login.tailscale.com/admin/dns), turn on **MagicDNS** and **HTTPS Certificates**.
   (Settings > iPhone on the Mac tells you if either is off.)
3. On the Mac: Settings > **iPhone** > **Turn on phone access**.
4. Click **Pair a phone** and point the iPhone's Camera at the QR code. Tap the link: Safari opens PC Deal Hunter, already paired.
5. In Safari, tap Share, then **Add to Home Screen**.
6. Open the new icon. The Home Screen app needs its own pairing, so click **Pair a phone** on the Mac again and type the code it shows.
7. For alerts: on the iPhone, tap More > Notifications > **Allow**. On the Mac, turn on Settings > Notifications > **Also send alerts to my iPhone**.
8. In the Tailscale iPhone app, turn on **On Demand** (or just leave it connected).

Good to know:
- Only your own devices on your tailnet can reach the Mac, and each phone must be paired with a code from the Mac. It's never put
  on the public internet (no Tailscale Funnel), and the app's server only listens on the Mac itself (127.0.0.1).
- The Mac must be on, awake and online for searches. **Keep this Mac awake while plugged in** (Settings > iPhone) helps. If the Mac
  can't be reached, the phone shows the last results it saved.
- Notifications need iOS 16.4 or later, and only work from the Home Screen app, not from Safari.

### Command line
The same searches work in Terminal:
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your eBay App ID and Cert ID in .env
python dealhunter.py check-keys
python dealhunter.py compare
```
Other commands: `parts "RX 7800 XT"`, `prebuilt "RX 9070"`, `leads`, `watch` and `check-inbox`. `.env` is git-ignored.

## How it chooses
- For every qualifying graphics card, it finds the cheapest complete, compatible build (checked against brute force in the tests).
- **Best value** is the lowest cost per unit of 4K speed. A cheaper choice within 3% wins.
- **Fastest** fits the budget and puts leftover money into 2TB of storage, then the power supply, then RAM, up to sensible limits.
- A prebuilt counts as a match only with an RTX 4070 or RX 7800 XT class graphics card or faster, 16GB+ of graphics memory, 32GB+ of
  RAM and 1TB+ of storage, within budget (all of these can be changed). If the title, the option and eBay's item details disagree,
  or something isn't stated, it isn't counted. Old processors (Intel before 12th gen, Ryzen before 5000) are near misses at best.
- It can't check everything. Each build lists what to confirm, such as whether the graphics card fits the case.

## Rules
- New or good-condition used: open box, refurbished grades, Excellent, Very Good, and plain "Used". Never "For parts".
- Sellers need 98%+ feedback and 50+ ratings. Buy It Now only, unless you include auctions, which are never counted as matches.
- Sorted by item price plus shipping. Estimated sales tax counts toward the budget unless you turn that off in Settings. The tax
  rate is 0 until you set your state's rate in `config.yaml` (see below).
- Titles, condition notes and descriptions are screened for problems ("as-is", "untested", "no GPU", mining cards...). Sentences
  about return policies are recognized and ignored.
- Power supplies, SSDs and motherboards must be new. Used RAM must be from a lifetime-warranty brand.
- Builds only use power supplies and SSDs from known brands, motherboards whose 4 RAM slots eBay confirms, and a cooler strong
  enough for the processor.
- Listings priced far below normal for the part are left out of builds. Accessories are filtered out.

## Changing the rules: config.yaml
Budget, graphics memory, RAM, storage, ZIP code, "Used" listings and graphics card brands are in the app's Settings. Everything
else is in `config.yaml`:
- `location.tax_rate`: your state's sales tax, for example `0.06` for 6%.
- `target`: the default budget and what a prebuilt needs to count as a match, including the near-miss limits.
- `parts`: which parts must be new, the trusted power supply and SSD brands, and how much the "fastest" build may add to each part.
- `requirements`: the parts build rules, such as DDR5, power supply watts and rating, and processor sockets.
- `reject_phrases`: words that rule a listing out.
- `gpu_table`: each graphics card's estimated 4K speed (RTX 5090 = 100), graphics memory and power. These are estimates: change a
  speed if you disagree, or add a card by copying a line.
- `cpu_table`: the processors a build may use.
- `leads`: the deal-site feeds and the alert-email senders.

The app keeps its own copy of `config.yaml`, so run `./build_app.sh --install` after editing it.

## Privacy
- Your eBay keys, alert-inbox password, settings, results and price history stay on your Mac, in
  `~/Library/Application Support/PC Deal Hunter/`, readable only by your account. They're never put in the app or the project folder.
- The app only talks to eBay's API, the deal sites' RSS feeds and your own mail server (if you set up the alert inbox). With the
  iPhone app, it also uses your own Tailscale network and Apple's push service, and notifications are encrypted for your phone first.
- There are no analytics, no tracking and no accounts.

## Data sources and terms
- Builds, searches and watches use eBay's official APIs (Browse, Taxonomy and OAuth), under each user's own eBay developer account
  and [eBay's API License Agreement](https://developer.ebay.com/join/api-license-agreement).
- Store deals come from public RSS feeds: deal listings from **DealNews** ([dealnews.com](https://www.dealnews.com)) and the deals
  feed from Tom's Hardware. Each lead links back to its source.
- The app checks each site's robots.txt before reading a feed and skips anything it disallows. It waits 2.5 seconds between
  requests to the same site, and reuses results for 15 minutes.
- There's no scraping of web pages, and no getting around sign-ins, CAPTCHAs or other bot protection.

## Disclaimer
**Not affiliated with or endorsed by eBay, DealNews, Tom's Hardware, PCPartPicker, Slickdeals or Tailscale. Prices are estimates;
always check the listing before you buy.**

## Credits
Built by Max St. Peter ([@maxcraftcity](https://github.com/maxcraftcity)).

## License
MIT. See [LICENSE](LICENSE).
