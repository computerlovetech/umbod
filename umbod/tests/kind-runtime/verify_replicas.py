import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep, time_ns
from typing import Any
from uuid import uuid4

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
    async with (
        asyncio.timeout(30),
        Client(transport, mode='legacy') as legacy,
        Client(StreamableHttpTransport('http://127.0.0.1:8013/mcp', headers=authorization())) as admin,
        Client(mcp_transport()) as modern,
        modern.listen(tools_list_changed=True) as changes,
    ):
        assert 'report_diagnostic' in {tool.name for tool in await legacy.list_tools()}
        assert transport.get_session_id() is None
        async with httpx2.AsyncClient(base_url='http://127.0.0.1:8000', headers=authorization(), timeout=10) as api:
            groups = (await api.get('/api/admin/groups')).raise_for_status().json()['groups']
            instance, = (group['instance_id'] for group in groups if group['group_id'] == 'admin')
            path = f'/api/admin/permissions/targets/group/{instance}/tool-exposure'
            snapshot = (await api.get(path)).raise_for_status().json()
            assert snapshot['providers'] == []
            assert snapshot['target'] == {'kind': 'group', 'target_id': instance}
        grants = await admin.call_tool('admin_inspect', {'request': {'operation': 'read_group_grants', 'group_id': 'admin'}})
        registration = grants.structured_content['result']['result']
        assert registration['instance_id'] == instance
        inspect = {'request': {'operation': 'read_internal_tool_exposure', 'provider': 'agent-behaviour'}}
        initial = await admin.call_tool('admin_inspect', inspect)
        current = initial.structured_content['result']['result']
        original = current['policy']
        assert original['mode'] == 'direct' and 'admin' not in original['groups']
        deferred = {**original, 'groups': {**original['groups'], 'admin': {'mode': 'deferred'}}}
        for mode, policy in (('deferred', deferred), ('inherit', original)):
            await admin.call_tool('admin_apply', {'request': {
                'operation': 'patch_group_grant', 'group_id': 'admin', 'instance_id': instance,
                'patch': {
                    'operation': 'set_internal_exposure', 'provider_key': 'internal:agent-behaviour',
                    'expected_revision': current['revision'], 'mode': mode,
                },
            }})
            inspected = await admin.call_tool('admin_inspect', inspect)
            saved = inspected.structured_content['result']['result']
            assert saved == {'revision': current['revision'] + 1, 'policy': policy}
            current = saved
            assert isinstance(await anext(changes), ToolsListChanged)
            for client in (modern, legacy):
                names = {tool.name for tool in await client.list_tools()}
                assert ('report_diagnostic' in names) == ('admin' not in policy['groups'])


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


def export_telemetry(api: httpx2.Client) -> str:
    path = '/api/me/personal-access-tokens'
    response = api.post(path, headers=authorization(), json={
        'name': 'Replica telemetry check', 'permissions': {'telemetry': 'write'}, 'expires_at': None,
    })
    assert response.status_code == 201
    issued = response.json()
    try:
        tool = 'replica-' + uuid4().hex
        send_log(issued['token'], tool)
        return tool
    finally:
        revoked = api.delete(path + '/' + issued['metadata']['token_id'], headers=authorization())
        assert revoked.status_code == 204


def send_log(token: str, tool: str) -> None:
    httpx2.post(
        'http://127.0.0.1:4318/v1/logs',
        headers={'Authorization': 'Bearer ' + token},
        json={'resourceLogs': [{
            'resource': {'attributes': [{'key': 'service.name', 'value': {'stringValue': 'codex'}}]},
            'scopeLogs': [{'logRecords': [{
                'eventName': 'codex.tool_result', 'timeUnixNano': str(time_ns()),
                'attributes': [
                    {'key': 'tool.name', 'value': {'stringValue': tool}},
                    {'key': 'success', 'value': {'boolValue': True}},
                ],
            }]}],
        }]},
        timeout=10,
    ).raise_for_status()


def read_telemetry(api: httpx2.Client, tool: str) -> None:
    assert tool.startswith('replica-')
    now = datetime.now(timezone.utc)
    selection = {
        'from': (now - timedelta(hours=1)).isoformat(),
        'to': (now + timedelta(minutes=5)).isoformat(),
        'tool': tool, 'operation': 'execute_tool', 'outcome': 'success',
    }
    for scope in ('admin', 'me'):
        deadline = monotonic() + 30
        while True:
            response = api.get(f'/api/{scope}/activity/summary', headers=authorization(), params=selection)
            count = response.raise_for_status().json()['totals']['tool_executions']
            if count:
                assert count == 1
                break
            assert monotonic() < deadline, f'Replica export missing from {scope} Activity'
            sleep(0.25)


def verify(operation: str, target: str) -> None:
    if operation == 'bucket':
        asyncio.run(create_bucket(target))
        return
    with httpx2.Client(base_url='http://127.0.0.1:8000', timeout=30) as api:
        if operation == 'export-telemetry':
            sys.stdout.write(export_telemetry(api))
        elif operation == 'read-telemetry':
            read_telemetry(api, target)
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
