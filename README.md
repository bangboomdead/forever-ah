# WoW Forever: US PvP Horde auction house tracker

Live dashboard: the GitHub Pages site for this repo.

Every 15 minutes a GitHub Actions workflow (`.github/workflows/collect.yml`) downloads the Horde auction
house (house 113) from Blizzard's public Game Data API, saves a summary per item to the `data` branch
(about 45 days kept), and rebuilds the dashboard. Prices are in copper. No personal data is stored.
