import asyncio
import os
import sys
from typing import Any

import httpx2
from aiobotocore.session import get_session
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.client.subscriptions import ToolsListChanged


FILES = '/api/me/filesystem'
CONTENT = b'cross-replica S3 upload'


async def create_bucket(endpoint: str) -> None:
    async with get_session().create_client('s3', region_name='us-east-1', endpoint_url=endpoint) as client:
        await client.create_bucket(Bucket='shared-files')


def authorization() -> dict[str, str]:
    return {'Authorization': 'Bearer ' + os.environ['UMBOD_MCP_TEST_BEARER_TOKEN']}


def set_reporting(api: httpx2.Client, enabled: bool) -> None:
    path = '/api/admin/agent-behaviour/configuration'
    current = api.get(path, headers=authorization()).raise_for_status().json()
    api.put(path, headers=authorization(), json={
        'expected_revision': current['revision'], 'reporting_enabled': enabled,
        'patterns': current['patterns'], 'playbooks': current['playbooks'],
    }).raise_for_status()


def mcp_transport() -> StreamableHttpTransport:
    return StreamableHttpTransport('http://127.0.0.1:8011/mcp', headers=authorization())


async def verify_sessionless_updates() -> None:
    transport = mcp_transport()
    path = '/api/admin/system-settings/internal-providers/agent-behaviour/exposure'
    async with (
        asyncio.timeout(30),
        Client(transport, mode='legacy') as legacy,
        Client(mcp_transport()) as modern,
        modern.listen(tools_list_changed=True) as changes,
    ):
        assert 'report_diagnostic' in {tool.name for tool in await legacy.list_tools()}
        assert transport.get_session_id() is None
        async with httpx2.AsyncClient(base_url='http://127.0.0.1:8000', headers=authorization(), timeout=10) as api:
            revision = (await api.get(path)).raise_for_status().json()['exposure']['revision']
            for mode in ('deferred', 'direct'):
                updated = await api.patch(path, json={
                    'operation': 'set_tool_exposure', 'expected_revision': revision,
                    'policy': {'mode': 'direct', 'groups': {'admin': {'mode': mode}} if mode == 'deferred' else {}},
                })
                revision = updated.raise_for_status().json()['exposure']['revision']
                assert isinstance(await anext(changes), ToolsListChanged)
                for client in (modern, legacy):
                    names = {tool.name for tool in await client.list_tools()}
                    assert ('report_diagnostic' in names) == (mode == 'direct')


async def verify_mcp(enabled: bool) -> None:
    client: Client[Any] = Client(mcp_transport())
    async with client, asyncio.timeout(30):
        while True:
            names = {tool.name for tool in await client.list_tools()}
            if ('report_diagnostic' in names) == enabled:
                return
            await asyncio.sleep(0.25)


def begin(api: httpx2.Client) -> str:
    home = api.get(FILES + '/browse').raise_for_status().json()['node']['id']
    response = api.post(f'{FILES}/nodes/{home}/uploads', json={
        'name': 'shared.bin', 'size_bytes': len(CONTENT),
        'metadata': {'content_type': 'application/octet-stream', 'attributes': {}},
    })
    session = response.raise_for_status().json()
    transfer = session['transfer']
    assert transfer['url'].startswith(os.environ['UMBOD_FILESYSTEM_S3_ENDPOINT_URL'] + '/')
    uploaded = httpx2.put(transfer['url'], content=CONTENT, headers=transfer['headers'], timeout=30)
    assert uploaded.is_success, uploaded.status_code
    return session['complete_url']


def export_telemetry(api: httpx2.Client) -> None:
    path = '/api/me/personal-access-tokens'
    response = api.post(path, headers=authorization(), json={
        'name': 'Replica telemetry check', 'permissions': {'telemetry': 'write'}, 'expires_at': None,
    })
    assert response.status_code == 201
    issued = response.json()
    try:
        send_log(issued['token'])
    finally:
        revoked = api.delete(path + '/' + issued['metadata']['token_id'], headers=authorization())
        assert revoked.status_code == 204


def send_log(token: str) -> None:
    httpx2.post(
        'http://127.0.0.1:4318/v1/logs',
        headers={'Authorization': 'Bearer ' + token},
        json={'resourceLogs': [{'scopeLogs': [{'logRecords': [{
            'eventName': 'replica.analytics.check', 'timeUnixNano': '1767226200000000000',
        }]}]}]},
        timeout=10,
    ).raise_for_status()


def read_telemetry(api: httpx2.Client) -> None:
    query = {
        'time_range': {'start': '2026-01-01T00:00:00Z', 'end': '2026-01-02T00:00:00Z'},
        'filters': [{'dimension': 'event_name', 'values': ['replica.analytics.check']}],
        'group_by': ['event_name'], 'bucketing': {'kind': 'none'},
        'pagination': {'limit': 10, 'offset': 0},
    }
    for scope in ('admin', 'me'):
        response = api.post(f'/api/{scope}/telemetry/log-counts', headers=authorization(), json=query)
        rows = response.raise_for_status().json()['rows']
        assert len(rows) == 1 and rows[0]['count'] == 1


def verify(operation: str, target: str) -> None:
    if operation == 'bucket':
        asyncio.run(create_bucket(target))
        return
    with httpx2.Client(base_url='http://127.0.0.1:8000', timeout=30) as api:
        if operation == 'export-telemetry':
            export_telemetry(api)
        elif operation == 'read-telemetry':
            read_telemetry(api)
        elif operation == 'begin':
            api.post('/api/admin/groups', headers=authorization(), json={'group_id': 'admin'}).raise_for_status()
            set_reporting(api, True)
            asyncio.run(verify_mcp(True))
            sys.stdout.write(begin(api))
        elif operation == 'complete':
            asyncio.run(verify_mcp(True))
            asyncio.run(verify_sessionless_updates())
            set_reporting(api, False)
            asyncio.run(verify_mcp(False))
            assert target.startswith(FILES + '/uploads/')
            sys.stdout.write(api.post(target).raise_for_status().json()['id'])
        else:
            assert operation == 'read'
            asyncio.run(verify_mcp(False))
            response = api.get(f'{FILES}/nodes/{target}/content?delivery=stream')
            assert response.raise_for_status().content == CONTENT


if __name__ == '__main__':
    verify(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else '')
