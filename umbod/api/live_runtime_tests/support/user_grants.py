import asyncio

import httpx2

from live_runtime_tests.support.mcp import checked


USER_DIRECTORY = "/api/admin/identity-directory/users"


async def observed_user_id(admin: httpx2.Client, caller: httpx2.Client, name: str) -> str:
    checked(caller.post("/api/me/identity-observations"), 204)
    async with asyncio.timeout(15):
        while True:
            response = admin.get(USER_DIRECTORY, params={"query": name, "limit": 1})
            page = checked(response)
            assert response.headers["Cache-Control"] == "no-store"
            assert set(page) == {"users", "has_more"}
            if page["users"]:
                user, = page["users"]
                assert set(user) == {"user_id", "name"}
                assert page["has_more"] is False and user["name"] == name
                return user["user_id"]
            await asyncio.sleep(0.1)
