"""Generate finite SG account-scoped status evidence; never alter history coverage.

Review the official hours and account/product applicability before using output
as ALERTS_OANDA_LIVE_SESSION_PROFILES. This tool has no network/database access.
"""
import argparse
import json
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from alerts.calendar_profile import Profile

HOURS = 'https://www.oanda.com/sg-en/trading/hours-of-operation/'


def generate(scope, start, end, symbols):
    supported = {symbol: 17 for symbol in ('EUR_USD', 'GBP_USD', 'USD_CAD', 'USD_JPY', 'AUD_USD', 'AUD_JPY', 'GBP_JPY', 'NZD_USD')}
    supported['XAU_USD'] = 18
    if not symbols or set(symbols) - supported.keys():
        raise ValueError('Reviewed SG hours support only the explicit allowlist; unsupported: ' + ', '.join(sorted(set(symbols) - supported.keys())))
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError('Review requires timezone-aware boundaries')
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    if not 0 < (end - start).total_seconds() <= 7*86400:
        raise ValueError('Re-review this operational profile at least weekly')
    result = {}
    for symbol in symbols:
        reopen = supported[symbol]*60+4  # Exclude the minute preceding published open.
        closures = [{'start': day*1440+17*60, 'end': day*1440+reopen} for day in range(4)]
        closures.append({'start': 4*1440+17*60, 'end': 6*1440+reopen})
        value = {'revision': 'oanda-sg-live-hours-reviewed-' + start.date().isoformat(), 'source_session': {
            'source': 'oanda', 'channel': 'v20', 'environment': 'practice',
            'provider_symbol': symbol, 'account_scope': scope, 'timezone': 'America/New_York',
            'reviewed_start': start.isoformat(), 'reviewed_end': end.isoformat(),
            'evidence_url': HOURS,
            'applicability': 'User-confirmed OANDA SG account; reviewed SG regular hours as a finite Practice scheduling plan only. Excludes boundary minutes; not quote availability, minute coverage or holiday completeness. Review the official holiday table for this interval.',
            'weekly_closures': closures}}
        if symbol.startswith('NZD_') or symbol.endswith('_NZD'):
            zone = ZoneInfo('Pacific/Auckland')
            day = start.astimezone(zone).date() - timedelta(days=1)
            pauses = []
            while day <= end.astimezone(zone).date():
                lower = max(start, datetime.combine(day, time(7), zone).astimezone(UTC))
                upper = min(end, datetime.combine(day, time(7, 4), zone).astimezone(UTC))
                if lower < upper:
                    pauses.append({'start': lower.isoformat(), 'end': upper.isoformat(),
                        'kind': 'maintenance', 'reason': 'NZD six-minute Auckland pause; fully closed minute interiors',
                        'source': HOURS})
                day += timedelta(days=1)
            value['closures'] = pauses
        result[symbol] = Profile.model_validate(value).model_dump(mode='json')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account-scope', required=True, help='Opaque sha256 scope of the configured SG account')
    parser.add_argument('--reviewed-start', required=True)
    parser.add_argument('--reviewed-end', required=True)
    parser.add_argument('--symbols', default='EUR_USD,XAU_USD,GBP_USD')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = generate(args.account_scope, datetime.fromisoformat(args.reviewed_start),
        datetime.fromisoformat(args.reviewed_end), args.symbols.split(','))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    args.output.chmod(0o600)
