"""Canonical HTTP Archive crawl job profiles."""

import json
import os

PROFILES_DIR = os.path.dirname(os.path.abspath(__file__))

PROFILE_FILES = {
    'desktop': 'Desktop.json',
    'mobile': 'Mobile.json',
}


def load_profile(name):
    """Load and return a fresh copy of a named HTTP Archive crawl profile."""
    key = str(name).strip().lower()
    if key not in PROFILE_FILES:
        raise ValueError(
            'Unknown HTTP Archive profile {0!r} (expected one of: {1})'.format(
                name, ', '.join(sorted(PROFILE_FILES))
            )
        )
    profile_path = os.path.join(PROFILES_DIR, PROFILE_FILES[key])
    with open(profile_path, 'rt', encoding='utf-8') as f_in:
        return json.load(f_in)


def apply_profile(job):
    """Expand job['httparchive_profile'] defaults, letting job keys override."""
    if not isinstance(job, dict) or not job.get('httparchive_profile'):
        return job
    merged = load_profile(job['httparchive_profile'])
    merged.update(job)
    return merged
