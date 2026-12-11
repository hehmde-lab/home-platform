#!/usr/bin/env python3
"""Fail closed if a target GHCR chart package is public or cannot be verified."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CHARTS = {'home-platform', 'application'}
TOKEN = os.environ.get('GHCR_TOKEN', '')


def fetch(url, token=None):
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'home-platform-chart-publisher'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise RuntimeError('Could not verify package visibility') from None


def check(chart, phase):
    if chart not in CHARTS or phase not in {'before', 'after'} or not TOKEN:
        raise RuntimeError('Invalid chart visibility check inputs')
    name = 'home-platform/charts/' + chart
    scope = 'repository:hehmde-lab/' + name + ':pull'
    token_url = 'https://ghcr.io/token?' + urllib.parse.urlencode({'service': 'ghcr.io', 'scope': scope})
    status, data = fetch(token_url)
    if status == 200:
        anonymous_token = data.get('token') if isinstance(data, dict) else None
        if not anonymous_token:
            raise RuntimeError('Registry did not return an anonymous token')
        tags_status, _ = fetch('https://ghcr.io/v2/hehmde-lab/' + name + '/tags/list', anonymous_token)
        if tags_status == 200:
            raise RuntimeError('Target chart package is publicly readable; refusing publication')
        if tags_status not in {401, 403, 404}:
            raise RuntimeError('Could not verify anonymous package access')
    elif status not in {401, 403, 404}:
        raise RuntimeError('Could not verify anonymous package access')

    api = 'https://api.github.com/orgs/hehmde-lab/packages/container/' + urllib.parse.quote(name, safe='')
    for attempt in range(6 if phase == 'after' else 1):
        status, data = fetch(api, TOKEN)
        if status == 200:
            if not isinstance(data, dict) or data.get('name') != name or data.get('package_type') != 'container':
                raise RuntimeError('GitHub returned unexpected package identity')
            if data.get('visibility') != 'private':
                raise RuntimeError('Target chart package is not private')
            print('Verified private package:', name)
            return
        if status == 404 and phase == 'before':
            print('Package is not visible yet; GitHub creates new packages private by default:', name)
            return
        if status == 404 and phase == 'after' and attempt < 5:
            time.sleep(3)
            continue
        raise RuntimeError('Cannot verify package visibility; GitHub returned HTTP ' + str(status))


if __name__ == '__main__':
    try:
        check(*sys.argv[1:])
    except (RuntimeError, TypeError) as error:
        sys.exit(str(error))
