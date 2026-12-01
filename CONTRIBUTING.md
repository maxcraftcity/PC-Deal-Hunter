# Contributing

Thanks for helping. A few rules:
1. Run the tests before sending a pull request: `python -m pytest` (or `.venv/bin/python -m pytest`). They use fakes, so they
   need no keys and no network.
2. Keys go in `.env` or the app's Settings, and never in commits, tests, issues or screenshots. Test data must be made up: no
   seller names, item numbers or links from real listings.
3. No scraping: only official APIs and published feeds, robots.txt is respected, and nothing gets around bot protection.
