name: Daily Chesley Buy/Sell Signals Update

on:
  schedule:
    - cron: '40 22 * * 1-5'   # 화~토 07:40 KST (한·미 장 마감 후)
  workflow_dispatch:

permissions:
  contents: write

jobs:
  update-chesley-signals:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install dependencies
        run: pip install pykrx yfinance pandas lxml html5lib beautifulsoup4

      - name: Run Chesley signals updater
        run: python chesley_signal_updater.py

      - name: Commit updated JSON
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/chesley_signals_latest.json
          git diff --cached --quiet || git commit -m "Update Chesley signals JSON ($(date +'%Y-%m-%d %H:%M'))"
          git push
