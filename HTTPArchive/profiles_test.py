"""Tests for HTTP Archive crawl profile loading and merging."""

import json
import logging
import sys
import types
import zlib
from unittest.mock import MagicMock

import pytest

from HTTPArchive.profiles import apply_profile, load_profile
from internal.webpagetest import WebPageTest
from wptagent import WPTAgent, build_httparchive_job


def _make_wpt(nothrottle=False):
    wpt = WebPageTest.__new__(WebPageTest)
    wpt.options = types.SimpleNamespace(
        nothrottle=nothrottle,
        testrv=False,
        local_cli=False,
        testoutdir=None,
        noarchive=False,
        location=None,
        testurl=None,
        testspec=None,
    )
    wpt.last_test_result = None
    wpt.raw_job = None
    wpt.cpu_scale_multiplier = 1.0
    wpt.version = 'test'
    wpt.time_limit = 120
    wpt.fps = 10
    wpt.persistent_dir = '/tmp/wpt-test'
    wpt.work_servers_str = ''
    wpt.work_servers = []
    wpt.wpthost = ''
    wpt.cache = None
    wpt.scheduler_node = None
    wpt.health_check_server = None
    wpt.custom_metrics = {}
    return wpt


def test_load_desktop_profile():
    profile = load_profile('desktop')
    assert profile['browser'] == 'Chrome'
    assert profile['browser_width'] == 1920
    assert profile['browser_height'] == 1080
    assert 'mobile' not in profile


def test_load_mobile_profile_case_insensitive():
    profile = load_profile('Mobile')
    assert profile['mobile'] == 1
    assert profile['width'] == 412
    assert profile['height'] == 823
    assert profile['dpr'] == 1.75
    assert profile['ua_platform_version'] == '14.0.0'
    assert profile['ua_model'] == ''
    assert '; K)' in profile['uastring']


def test_load_unknown_profile_raises():
    with pytest.raises(ValueError):
        load_profile('tablet')


def test_apply_profile_merges_with_job_overrides():
    job = {
        'httparchive_profile': 'mobile',
        'lighthouse': 0,
        'width': 500,
    }
    merged = apply_profile(job)
    assert merged['lighthouse'] == 0
    assert merged['width'] == 500
    assert merged['height'] == 823
    assert merged['mobile'] == 1
    assert merged['dpr'] == 1.75
    assert merged['ua_platform_version'] == '14.0.0'
    assert merged['ua_model'] == ''
    assert '; K)' in merged['uastring']


def test_apply_profile_noop_without_profile_or_none():
    assert apply_profile(None) is None
    raw = {'url': 'https://example.com/', 'lighthouse': 0}
    assert apply_profile(raw) is raw


def test_build_httparchive_job_is_slim_and_avoids_cross_profile_leakage():
    desktop = build_httparchive_job('desktop', 'https://example.com/')
    assert desktop['httparchive_profile'] == 'desktop'
    assert desktop['url'] == 'https://example.com/'
    assert desktop['metadata']['layout'] == 'Desktop'
    assert 'browser_width' not in desktop
    assert 'browser_height' not in desktop

    # Overriding a desktop CLI job with a slim mobile testspec must not leak desktop dimensions
    desktop.update({'httparchive_profile': 'mobile'})
    expanded = apply_profile(desktop)
    assert expanded['width'] == 412
    assert expanded['height'] == 823
    assert 'browser_width' not in expanded
    assert 'browser_height' not in expanded


def test_process_job_json_preserves_raw_job_and_applies_nothrottle(caplog):
    slim_job = {
        'Test ID': '261228_Mx0_1',
        'url': 'https://example.com/',
        'httparchive_profile': 'mobile',
    }
    wpt = _make_wpt(nothrottle=True)
    with caplog.at_level(logging.ERROR):
        processed = wpt.process_job_json(slim_job)

    assert not caplog.records
    assert wpt.raw_job == slim_job
    assert 'width' not in wpt.raw_job
    assert 'bwIn' not in wpt.raw_job
    assert processed['width'] == 412
    assert processed['height'] == 823
    assert processed['dpr'] == 1.75
    assert processed['mobile'] == 1
    for key in ('bwIn', 'bwOut', 'latency', 'throttle_cpu'):
        assert key not in processed


def test_get_beanstalk_job_releases_on_unknown_profile(monkeypatch):
    fake_job = MagicMock()
    fake_job.body = zlib.compress(json.dumps({
        'Test ID': '261228_Xx0_1',
        'url': 'https://example.com/',
        'httparchive_profile': 'nonexistent',
    }).encode('utf-8'))

    fake_beanstalk = MagicMock()
    fake_beanstalk.reserve.return_value = fake_job
    fake_beanstalk.stats_job.return_value = {'timeouts': 0}

    fake_greenstalk = types.SimpleNamespace(TimedOutError=TimeoutError)
    monkeypatch.setitem(sys.modules, 'greenstalk', fake_greenstalk)

    agent = WPTAgent.__new__(WPTAgent)
    agent.options = types.SimpleNamespace(beanstalk='127.0.0.1')
    agent.beanstalk = fake_beanstalk
    agent.beanstalk_job = None
    agent.hostname = 'test-agent'
    agent.job = None
    agent.wpt = _make_wpt()

    agent.get_beanstalk_job()

    fake_beanstalk.release.assert_called_once_with(fake_job, delay=60)
    fake_beanstalk.delete.assert_not_called()
    assert agent.beanstalk_job is None
    assert agent.job is None
