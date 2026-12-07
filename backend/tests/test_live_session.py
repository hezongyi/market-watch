"""Finite session expiry, official boundary interiors, and DST-safe scheduling."""
import hashlib
import importlib.util
from datetime import datetime
from pathlib import Path

from alerts.live_session import session_status
from alerts.market_contracts import DatasetIdentity


def generator():
    spec = importlib.util.spec_from_file_location('live_session_generator',
        Path(__file__).parents[2] / 'scripts/oanda_live_sessions.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.generate


def at(value):
    return int(datetime.fromisoformat(value).timestamp()*1000)


def test_gold_forex_boundaries_and_expiry_do_not_certify_history_or_24x7_sources():
    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    profiles = generator()(scope, datetime.fromisoformat('2026-10-09T00:00:00+00:00'),
                           datetime.fromisoformat('2026-10-12T00:00:00+00:00'), ['EUR_USD', 'XAU_USD'])
    for symbol, end in [('EUR_USD', '2026-10-11T21:04:00+00:00'), ('XAU_USD', '2026-10-11T22:04:00+00:00')]:
        identity = DatasetIdentity(source='oanda', channel='v20', environment='practice',
            account_scope=scope, provider_symbol=symbol, basis='bid', calendar_version='candidate').model_dump()
        status = session_status(identity, profiles[symbol], at('2026-10-10T04:00:00+00:00'))
        assert status['market_session'] == 'closed' and status['next_session_at'] == at(end)
        assert session_status(identity, profiles[symbol], at(end))['market_session'] == 'unknown'
        assert session_status(identity, profiles[symbol], at(end)+60000)['market_session'] == 'scheduled_open'
        assert session_status(identity, profiles[symbol], at('2026-10-12T00:00:00+00:00'))['market_session'] == 'unknown'
        assert session_status(identity | {'source': 'other'}, profiles[symbol], at(end)-60000)['market_session'] == 'unknown'
        assert profiles[symbol]['closures'] == []  # This status proof adds no minute coverage.


def test_weekend_reopening_after_dst_shift_uses_source_timezone():
    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    profile = generator()(scope, datetime.fromisoformat('2026-10-30T00:00:00+00:00'),
        datetime.fromisoformat('2026-11-03T00:00:00+00:00'), ['EUR_USD'])['EUR_USD']
    identity = DatasetIdentity(source='oanda', channel='v20', environment='practice', account_scope=scope,
        provider_symbol='EUR_USD', basis='bid', calendar_version='candidate').model_dump()
    status = session_status(identity, profile, at('2026-10-31T04:00:00+00:00'))
    assert status['next_session_at'] == at('2026-11-01T22:04:00+00:00')
    assert session_status(identity, profile, status['next_session_at'])['market_session'] == 'unknown'
    assert session_status(identity, profile, status['next_session_at']+60000)['market_session'] == 'scheduled_open'
    from alerts.live_session import unclosed_milliseconds

    # Friday close to Sunday reopen spans the fall DST change. Only the two
    # five-second observed edges are outside the explicit closed interval.
    assert unclosed_milliseconds(identity, profile, at('2026-10-30T20:59:55+00:00'),
        at('2026-11-01T22:04:05+00:00')) == 10000
    assert unclosed_milliseconds(identity, profile, at('2026-10-30T20:59:00+00:00'),
        at('2026-11-01T22:04:05+00:00')) == 65000
    assert unclosed_milliseconds(identity, profile, at('2026-10-29T20:59:55+00:00'),
        at('2026-11-01T22:04:05+00:00')) is None


def test_daily_and_weekend_boundary_minutes_remain_unknown():
    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    profile = generator()(scope, datetime.fromisoformat('2026-10-05T00:00:00+00:00'),
        datetime.fromisoformat('2026-10-12T00:00:00+00:00'), ['XAU_USD'])['XAU_USD']
    identity = DatasetIdentity(source='oanda', channel='v20', environment='practice', account_scope=scope,
        provider_symbol='XAU_USD', basis='bid', calendar_version='candidate').model_dump()
    for boundary in ('2026-10-05T20:59:00+00:00', '2026-10-05T22:04:00+00:00',
                     '2026-10-09T20:59:00+00:00', '2026-10-11T22:04:00+00:00'):
        status = session_status(identity, profile, at(boundary))
        assert status['market_session'] == 'unknown' and not status['calendar_verified']
    assert session_status(identity, profile, at('2026-10-05T21:00:00+00:00'))['market_session'] == 'closed'
    assert session_status(identity, profile, at('2026-10-05T22:05:00+00:00'))['market_session'] == 'scheduled_open'


def test_explicit_closure_edges_and_split_week_continuity():
    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    profile = generator()(scope, datetime.fromisoformat('2026-10-05T00:00:00+00:00'),
        datetime.fromisoformat('2026-10-12T00:00:00+00:00'), ['EUR_USD'])['EUR_USD']
    identity = DatasetIdentity(source='oanda', channel='v20', environment='practice', account_scope=scope,
        provider_symbol='EUR_USD', basis='bid', calendar_version='candidate').model_dump()
    profile['source_session']['weekly_closures'] = []
    profile['closures'] = [{'start': '2026-10-06T10:00:00+00:00', 'end': '2026-10-06T10:03:00+00:00',
        'reason': 'Controlled maintenance fixture', 'source': 'https://example.test/maintenance', 'kind': 'maintenance'}]
    for stamp, expected in [('09:59', 'unknown'), ('10:00', 'closed'), ('10:02', 'closed'),
                            ('10:03', 'unknown'), ('10:04', 'scheduled_open')]:
        assert session_status(identity, profile, at('2026-10-06T'+stamp+':00+00:00'))['market_session'] == expected
    profile['closures'] = []
    profile['source_session']['reviewed_end'] = '2026-10-13T00:00:00+00:00'
    profile['source_session']['weekly_closures'] = [{'start': 0, 'end': 120},
        {'start': 4*1440+17*60, 'end': 7*1440}]
    for stamp in ('2026-10-12T03:59:00+00:00', '2026-10-12T04:00:00+00:00'):
        status = session_status(identity, profile, at(stamp))
        assert status['market_session'] == 'closed'
        assert status['next_session_at'] == at('2026-10-12T06:00:00+00:00')


def test_gbp_is_reviewed_fx_only_and_profile_window_stays_finite():
    import pytest

    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    generate = generator()
    start, end = map(datetime.fromisoformat, ['2026-10-24T00:00:00+00:00', '2026-10-31T00:00:00+00:00'])
    profiles = generate(scope, start, end, ['EUR_USD', 'GBP_USD', 'XAU_USD'])
    assert profiles['GBP_USD']['source_session']['weekly_closures'] == profiles['EUR_USD']['source_session']['weekly_closures']
    identity = DatasetIdentity(source='oanda', channel='v20', environment='practice', account_scope=scope,
        provider_symbol='GBP_USD', basis='bid', calendar_version='candidate').model_dump()
    assert session_status(identity, profiles['GBP_USD'], at('2026-10-25T21:05:00+00:00'))['market_session'] == 'scheduled_open'
    assert session_status(identity | {'account_scope': 'public'}, profiles['GBP_USD'], at('2026-10-24T06:00:00+00:00'))['market_session'] == 'unknown'
    with pytest.raises(ValueError, match='only'):
        generate(scope, start, end, ['USD_TRY'])
    with pytest.raises(ValueError, match='weekly'):
        generate(scope, start, datetime.fromisoformat('2026-11-02T00:00:00+00:00'), ['GBP_USD'])


def test_usdcad_reviewed_regular_fx_preserves_daily_edges_and_expiry():
    scope = 'sha256:' + hashlib.sha256(b'test-account').hexdigest()
    start, end = map(datetime.fromisoformat, ['2026-12-07T00:00:00+00:00', '2026-12-08T00:00:00+00:00'])
    profiles = generator()(scope, start, end, ['EUR_USD', 'USD_CAD', 'XAU_USD'])
    assert profiles['USD_CAD']['source_session']['weekly_closures'] == profiles['EUR_USD']['source_session']['weekly_closures']
    identity = DatasetIdentity(source='oanda', channel='v20', environment='practice', account_scope=scope,
        provider_symbol='USD_CAD', basis='bid', calendar_version='candidate').model_dump()
    for stamp, expected in [('2026-12-07T02:00:00+00:00', 'scheduled_open'),
                            ('2026-12-07T21:59:00+00:00', 'unknown'),
                            ('2026-12-07T22:00:00+00:00', 'closed'),
                            ('2026-12-07T22:04:00+00:00', 'unknown'),
                            ('2026-12-07T22:05:00+00:00', 'scheduled_open'),
                            ('2026-12-08T00:00:00+00:00', 'unknown')]:
        assert session_status(identity, profiles['USD_CAD'], at(stamp))['market_session'] == expected
    assert session_status(identity | {'provider_symbol': 'NZD_USD'}, profiles['USD_CAD'],
                          at('2026-12-07T02:00:00+00:00'))['market_session'] == 'unknown'
    import pytest
    with pytest.raises(ValueError, match='only'):
        generator()(scope, start, end, ['EUR_CHF'])
