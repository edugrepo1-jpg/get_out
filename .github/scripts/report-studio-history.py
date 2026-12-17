#!/usr/bin/env python3
"""Send the checked-out ROM commit subjects straight to the private Studio."""
import json
import hashlib
import hmac
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request


ENDPOINT = 'https://sleepyheadproject.pages.dev/hooks/studio/github-history'


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_history():
    source = os.environ['SOURCE_REF']
    output = subprocess.check_output(
        ['git', 'log', '-128', '-z', '--format=%H%x00%P%x00%ct%x00%s', source],
        text=True,
        encoding='utf-8',
        errors='replace',
    ).split('\0')
    if output[-1] == '':
        output.pop()
    if not output or len(output) % 4 != 0 or output[0] != source:
        raise ValueError('The checked-out ROM history is incomplete')
    commits = [
        {'sha': sha, 'parents': parents.split(), 'committedAt': int(timestamp), 'title': title.encode('utf-16-le')[:480].decode('utf-16-le', errors='ignore')}
        for sha, parents, timestamp, title in zip(output[0::4], output[1::4], output[2::4], output[3::4])
    ]
    opener = urllib.request.build_opener(RefuseRedirect())
    payload = json.dumps({
        'run': int(os.environ['GITHUB_RUN_ID']),
        'attempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
        'device': os.environ['DEVICE'],
        'source': source,
        'commits': commits,
    }, ensure_ascii=False).encode()
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'Sleepyhead-Studio-History/1.0',
    }
    secret = os.environ.get('STUDIO_ROM_HISTORY_SECRET', '')
    if secret:
        timestamp = str(int(time.time()))
        headers['X-Studio-History-Time'] = timestamp
        headers['X-Studio-History-Signature'] = hmac.new(
            secret.encode(), (timestamp + '\n').encode() + payload, hashlib.sha256,
        ).hexdigest()
    else:
        address = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
        separator = '&' if '?' in address else '?'
        audience = urllib.parse.urlencode({'audience': ENDPOINT})
        request = urllib.request.Request(address + separator + audience, headers={
            'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN'],
        })
        with opener.open(request, timeout=15) as response:
            headers['Authorization'] = 'Bearer ' + json.load(response)['value']
    request = urllib.request.Request(ENDPOINT, data=payload, headers=headers)
    for attempt in range(3):
        try:
            with opener.open(request, timeout=20) as response:
                if response.status != 202:
                    raise ValueError('The Studio did not accept the build history')
            print(f"Studio received {len(commits)} commit subjects for {os.environ['DEVICE']}.")
            break
        except urllib.error.HTTPError as error:
            if error.code not in (429, 502, 503, 504) or attempt == 2:
                status = error.headers.get('X-Studio-History-Status')
                detail = f' ({status})' if status in ('invalid-identity', 'invalid-signature') else ''
                raise SystemExit(f'Studio history request failed with HTTP {error.code}{detail}.') from None
            time.sleep(2 ** attempt)


if __name__ == '__main__':
    send_history()
