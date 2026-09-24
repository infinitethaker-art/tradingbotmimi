"""Read historical IEX or SIP data only; credentials never leave memory or get printed."""
import datetime
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pandas as pd
import pandas_market_calendars as mcal
import requests

ROOT = Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser()
parser.add_argument('--feed', choices=['iex','sip'], default='iex')
feed=parser.parse_args().feed
DEST = ROOT / '.tmp/validation_data'
if feed == 'sip':
    DEST = DEST / 'sip'
DEST.mkdir(parents=True,exist_ok=True)
FROZEN = {'as_of': '2026-09-05T00:00:00-04:00', 'bar_minutes': 15,
          'timestamp_convention': 'bar_start', 'dataset_kind': 'historical',
          'data_feed': feed, 'cost_bps_per_side': [0, 1, 2, 5],
          'candidates': {'unchanged_baseline': {'rsi_low': 35, 'rsi_high': 70,
              'min_relative_volume': 1.1, 'stop_loss_pct': .02, 'take_profit_pct': .04,
              'momentum_continuation': True, 'macd_exit': False, 'feature_lookback': 50}},
          'assumptions': {'notional_per_trade': 1600, 'initial_cash': 100000,
              'start_offset_minutes': 15, 'flatten_offset_minutes': 30},
          'walk_forward': {'train_sessions': 63, 'test_sessions': 21,
              'embargo_sessions': 1, 'holdout_days': 28}}
prereg = DEST / 'preregistered_baseline.json'
if prereg.exists():
    assert json.loads(prereg.read_text()) == FROZEN, 'Refusing post-data changes'
else:
    prereg.write_text(json.dumps(FROZEN, indent=2), encoding='utf-8')

proc = subprocess.run([shutil.which('railway.exe') or shutil.which('railway.cmd'),
    'variable', 'list', '-p', '6b144ecb-c9f2-4868-b803-c10bd9e7528e', '-s', 'worker',
    '-e', 'production', '--json'], capture_output=True, text=True, timeout=30, check=True)
variables = json.loads(proc.stdout)
assert variables.get('PAPER_TRADING', '').lower() == 'true'
assert variables.get('ALPACA_DATA_FEED') == 'iex'
headers = {'APCA-API-KEY-ID': variables['ALPACA_API_KEY'],
           'APCA-API-SECRET-KEY': variables['ALPACA_SECRET_KEY']}
schedule = mcal.get_calendar('NYSE').schedule('2025-01-01', '2026-09-04')
schedule[['market_open', 'market_close']].to_csv(DEST / 'schedule.csv', index=False)
digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
for symbol in ('SPY', 'QQQ'):
    target = DEST / f'{symbol}.csv'
    manifest_path = DEST / f'{symbol}_manifest.json'
    if target.exists():
        if not manifest_path.exists():
            raise RuntimeError(f'{symbol}: cached bars lack a manifest; use a separate dataset directory')
        previous = json.loads(manifest_path.read_text(encoding='utf-8'))
        if (previous['bars_sha256'] != digest(target)
                or previous['schedule_sha256'] != digest(DEST / 'schedule.csv')):
            raise RuntimeError(f'{symbol}: cached dataset changed; refusing to replace provenance')
        print(f'{symbol}: existing dataset verified; original download provenance preserved', flush=True)
        continue
    if not target.exists():
        rows, token, pages = [], None, 0
        while True:
            params = {'symbols': symbol, 'timeframe': '15Min', 'feed': feed,
                'start': '2025-01-01T00:00:00Z', 'end': '2026-09-05T03:59:59Z',
                'adjustment': 'raw', 'sort': 'asc', 'limit': 10000}
            if token:
                params['page_token'] = token
            response = requests.get('https://data.alpaca.markets/v2/stocks/bars',
                                    headers=headers, params=params, timeout=30)
            if response.status_code != 200:
                raise RuntimeError(f'Historical request failed: HTTP {response.status_code}')
            body = response.json()
            rows.extend(body.get('bars', {}).get(symbol, []))
            pages += 1
            print(f'{symbol}: page {pages}, {len(rows)} bars', flush=True)
            next_token = body.get('next_page_token')
            if not next_token:
                break
            assert next_token != token, 'Pagination token did not advance'
            token = next_token
        assert rows, 'No data returned'
        bars = pd.DataFrame(rows).rename(columns={'t':'timestamp','o':'open','h':'high',
            'l':'low','c':'close','v':'volume','vw':'vwap','n':'trade_count'})
        bars['symbol'], bars['data_feed'] = symbol, feed
        bars.to_csv(target, index=False)
    manifest = {**FROZEN, 'symbol': symbol, 'bars_csv': target.name,
        'bars_sha256': digest(target), 'schedule_csv': 'schedule.csv',
        'schedule_sha256': digest(DEST / 'schedule.csv'), 'source':
        f'Alpaca historical stock bars REST API; {feed}; raw adjustment; complete pagination',
        'downloaded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'{symbol}: dataset and hash manifest saved', flush=True)
