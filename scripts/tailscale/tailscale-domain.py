"""Discover the tailnet DNS suffix through the platform operator's OAuth client."""
import base64
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request


class OperatorNotRegistered(ValueError):
    pass


def domain_from_devices(devices):
    suffixes = set()
    for device in devices:
        if device.get('hostname') != 'tailscale-operator' or 'tag:k8s-operator' not in device.get('tags', []):
            continue
        name = device.get('name', '').removesuffix('.')
        match = re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net)', name)
        if not match:
            raise ValueError('operator has an invalid DNS name')
        suffixes.add(match.group(1))
    if not suffixes:
        raise OperatorNotRegistered('operator DNS suffix is missing')
    if len(suffixes) != 1:
        raise ValueError('operator DNS suffix is ambiguous')
    return suffixes.pop()


def main():
    secret = json.loads(subprocess.check_output(
        ['kubectl', '-n', 'tailscale', 'get', 'secret', 'operator-oauth', '-o', 'json'],
        stderr=subprocess.DEVNULL))['data']
    credentials = {key: base64.b64decode(secret[key], validate=True).decode() for key in ('client_id', 'client_secret')}
    credentials.update(grant_type='client_credentials', scope='devices:core', tags='tag:k8s-operator')
    request = urllib.request.Request('https://api.tailscale.com/api/v2/oauth/token',
                                     urllib.parse.urlencode(credentials).encode())
    with urllib.request.urlopen(request, timeout=30) as response:
        token = json.load(response)['access_token']
    request = urllib.request.Request('https://api.tailscale.com/api/v2/tailnet/-/devices',
                                     headers={'Authorization': 'Bearer ' + token})
    for attempt in range(12):
        with urllib.request.urlopen(request, timeout=30) as response:
            devices = json.load(response)['devices']
        try:
            print(domain_from_devices(devices))
            return
        except OperatorNotRegistered:
            if attempt == 11:
                raise
            time.sleep(5)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('Cannot discover the Tailscale operator DNS suffix. Check operator registration and OAuth access, then retry setup.')
