import json
import sys
from urllib.parse import urlsplit

import httpx2


ISSUER = 'https://personal-runtime.kind.invalid'
ADMIN = '/api/admin/connectors/mcp'
PERSONAL = '/api/me/connectors/mcp'


def publish(api: httpx2.Client) -> str:
    created = api.post(ADMIN + '/personal-oauth', json={
        'metadata': {
            'display_name': 'Replica sign-in', 'capability_description': 'Replica test',
            'public_path': '/mcp/proxies/replica-test',
        },
        'configuration': {
            'endpoint_url': ISSUER + '/mcp',
            'oauth_configuration': {
                'requested_scopes': ['read'],
                'client': {'kind': 'preconfigured_public', 'issuer_url': ISSUER, 'client_id': 'kind-personal-client'},
            },
        },
    }).raise_for_status().json()
    assert created['outcome'] == 'ready'
    assert created['connector']['publication_status'] == 'unpublished'
    connector = created['connector']['connector_id']
    api.post(f'/api/admin/connectors/downstream_mcp/{connector}/publish').raise_for_status()
    groups = api.get('/api/admin/groups').raise_for_status().json()['groups']
    instance, = (group['instance_id'] for group in groups if group['group_id'] == 'admin')
    grants = f'/api/admin/permissions/targets/group/{instance}/connector-grants'
    updated = api.patch(grants, json={
        'operation': 'patch_connectors',
        'connectors': [{'connector_id': connector, 'permission_status': 'enabled'}],
    })
    assert updated.status_code == 204 and not updated.content
    assert connector in api.get(grants).raise_for_status().json()['connectors']
    personal = f'{PERSONAL}/{connector}'
    api.put(personal + '/enablement', json={'enabled': True}).raise_for_status()
    return personal


def start(api: httpx2.Client) -> None:
    shared = api.get(ADMIN + '/oauth/status')
    assert shared.status_code == 503
    assert shared.json()['detail']['code'] == 'oauth_host_unavailable'
    personal = publish(api)
    started = api.post(personal + '/oauth/attempts', json={}).raise_for_status().json()
    url = started['authorization_url']
    assert url.startswith(ISSUER + '/authorize?')
    consent = httpx2.get(url + '&owner=alice', timeout=30)
    assert consent.status_code == 302
    callback = urlsplit(consent.headers['location'])
    assert callback.hostname == 'umbod-runtime.kind.invalid'
    assert callback.path == '/api/oauth/downstream-mcp/callback'
    json.dump({'personal': personal, 'callback': callback.path + '?' + callback.query}, sys.stdout)


def finish(api: httpx2.Client, replay: bool) -> None:
    attempt = json.load(sys.stdin)
    connector = attempt['personal'].rsplit('/', 1)[1]
    overview = api.get(f'{ADMIN}/{connector}/personal-oauth').raise_for_status().json()
    assert overview['outcome'] == 'ready'
    assert overview['setup']['policy_revision'] == overview['policy']['revision']
    if not replay:
        invalid = api.get('/api/oauth/downstream-mcp/callback', params={
            'state': 'wrong-state', 'code': 'wrong-code', 'iss': ISSUER,
        })
        assert invalid.status_code == 400
        assert httpx2.get(ISSUER + '/control', timeout=30).raise_for_status().json()['token_requests'] == 0
    callback = api.get(attempt['callback'])
    assert callback.status_code == (400 if replay else 200), callback.status_code
    assert callback.headers['cache-control'] == 'no-store'
    assert api.get(attempt['personal']).raise_for_status().json()['has_authorization'] is True
    assert httpx2.get(ISSUER + '/control', timeout=30).raise_for_status().json()['token_requests'] == 1


if __name__ == '__main__':
    with httpx2.Client(base_url='http://127.0.0.1:8000', timeout=60) as client:
        if sys.argv[1] == 'start':
            start(client)
        else:
            finish(client, replay=sys.argv[1] == 'replay')
