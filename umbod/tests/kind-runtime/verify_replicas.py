import asyncio
import os
import sys
from typing import Any

import httpx
from aiobotocore.session import get_session
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


FILES = '/api/me/filesystem'
CONTENT = b'cross-replica S3 upload'


async def create_bucket(endpoint: str) -> None:
    async with get_session().create_client('s3', region_name='us-east-1', endpoint_url=endpoint) as client:
        await client.create_bucket(Bucket='shared-files')


def authorization() -> dict[str, str]:
    return {'Authorization': 'Bearer ' + os.environ['UMBOD_MCP_TEST_BEARER_TOKEN']}


def set_reporting(api: httpx.Client, enabled: bool) -> None:
    path = '/api/admin/agent-behaviour/configuration'
    current = api.get(path, headers=authorization()).raise_for_status().json()
    api.put(path, headers=authorization(), json={
        'expected_revision': current['revision'], 'reporting_enabled': enabled,
        'patterns': current['patterns'], 'playbooks': current['playbooks'],
    }).raise_for_status()


async def verify_mcp(enabled: bool) -> None:
    transport = StreamableHttpTransport('http://127.0.0.1:8011/mcp', headers=authorization())
    client: Client[Any] = Client(transport)
    async with client, asyncio.timeout(30):
        while True:
            names = {tool.name for tool in await client.list_tools()}
            if ('report_diagnostic' in names) == enabled:
                return
            await asyncio.sleep(0.25)


def begin(api: httpx.Client) -> str:
    home = api.get(FILES + '/browse').raise_for_status().json()['node']['id']
    response = api.post(f'{FILES}/nodes/{home}/uploads', json={
        'name': 'shared.bin', 'size_bytes': len(CONTENT),
        'metadata': {'content_type': 'application/octet-stream', 'attributes': {}},
    })
    session = response.raise_for_status().json()
    transfer = session['transfer']
    assert transfer['url'].startswith(os.environ['UMBOD_FILESYSTEM_S3_ENDPOINT_URL'] + '/')
    uploaded = httpx.put(transfer['url'], content=CONTENT, headers=transfer['headers'], timeout=30)
    assert uploaded.is_success, uploaded.status_code
    return session['complete_url']


def verify(operation: str, target: str) -> None:
    if operation == 'bucket':
        asyncio.run(create_bucket(target))
        return
    with httpx.Client(base_url='http://127.0.0.1:8000', timeout=30) as api:
        if operation == 'begin':
            set_reporting(api, True)
            asyncio.run(verify_mcp(True))
            sys.stdout.write(begin(api))
        elif operation == 'complete':
            asyncio.run(verify_mcp(True))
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
