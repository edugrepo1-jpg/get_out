#!/usr/bin/env python3
"""Send the checked-out ROM commit subjects straight to the private Studio."""
import json
import base64
import os
import subprocess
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
    address = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
    separator = '&' if '?' in address else '?'
    audience = urllib.parse.urlencode({'audience': ENDPOINT})
    request = urllib.request.Request(address + separator + audience, headers={
        'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN'],
    })
    with opener.open(request, timeout=15) as response:
        identity = json.load(response)['value']
    payload = json.dumps({
        'run': int(os.environ['GITHUB_RUN_ID']),
        'attempt': int(os.environ['GITHUB_RUN_ATTEMPT']),
        'device': os.environ['DEVICE'],
        'source': source,
        'commits': commits,
    }, ensure_ascii=False).encode()
    request = urllib.request.Request(ENDPOINT, data=payload, headers={
        'Authorization': 'Bearer ' + identity,
        'Content-Type': 'application/json',
    })
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 202:
                raise ValueError('The Studio did not accept the build history')
    except urllib.error.HTTPError as error:
        if error.code == 403:
            segment = identity.split('.')[1]
            claims = json.loads(base64.urlsafe_b64decode(segment + '=' * (-len(segment) % 4)))
            expected = {
                'repository': 'edugrepo1-jpg/get_out', 'repository_id': '1492366260',
                'workflow_ref': 'edugrepo1-jpg/get_out/.github/workflows/build.yml@refs/heads/main',
                'environment': 'rom-source', 'event_name': 'workflow_dispatch',
                'ref': 'refs/heads/main', 'runner_environment': 'github-hosted', 'aud': ENDPOINT,
            }
            mismatches = [field for field, value in expected.items() if claims.get(field) != value]
            raise ValueError(f'Studio denied the history identity. Mismatched claims: {mismatches}') from None
        raise


if __name__ == '__main__':
    send_history()
