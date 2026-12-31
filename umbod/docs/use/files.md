---
description: Give groups a shared file workspace, share single files and folders, and let agents read and write them.
---

# Files

People and agents work on the same files. Files live in namespaces:

| Namespace | Who has access |
| --- | --- |
| **My files** | Only you, except for items you share |
| A shared namespace | The users, groups and named agents an administrator assigns |

Use a shared namespace when a group needs the same files. Share a single item when a person, group or named agent needs only that file or folder.

## Create a shared namespace

You need to be an administrator.

1. Open **Administration → Access → Shared namespaces** and choose **+**. Give it a name and, optionally, a description.
2. Open **Administration → Access → Permissions → Filesystem** and select a group or [individual user](../self-host/operate.md#grant-access-to-one-user).
3. Choose **Read** or **Read and write** for the namespace.
4. Choose **Save permissions**.

Creating the namespace and assigning access save separately. Group access changes also save one namespace at a time. If a later change conflicts, earlier saves stand. Review outstanding changes against the current permissions. If a group was recreated, select the new registration explicitly.

**Check:** sign in as the user or a member of the group and find the namespace under **Files → Shared namespaces**.

To delete an empty shared namespace, select it under **Administration → Access → Shared namespaces** and choose **Delete**. Check the name, ID and both revisions before approving. This permanently removes the root, description and all user, group and agent assignments for this namespace. Cancel to leave them unchanged.

| Permission | Allows |
| --- | --- |
| Read | Browse and read |
| Read and write | Also create, upload, rename, move, edit descriptions, and delete files |

Administrators manage namespaces without seeing their contents. To browse one, you need to be in an assigned group yourself.

## Share a file or folder

1. Open the item's actions and choose **Share**.
2. Choose **Groups**, **Users** or **Agents**. Search by name and check the ID before choosing an agent. If several kinds of managed recipients are available, choose **Managed recipients** instead of **Agents**.
3. Select **Discover** so the recipient can find the item. Add **Read** for file contents, **Write** for edits or creating items inside a folder, **Delete** for deleting files, or **Share** for managing access. These rights are independent.
4. For a folder, **Include contents** extends this share to existing and future contents, stopping at any independent folder. Save the changes.

**Grant Share only to trusted recipients.** They can grant any of the five rights, even ones they lack, including to themselves or their group. They can extend the combined rights to folder contents. Removing their share does not undo grants they made.

Permissions add up. A read-only share cannot take away write access from a namespace or another share. Sharing does not grant sign-in, activate an agent, or expose the item's parent or siblings.

## Manage access to a shared folder separately

To give colleagues read-only access to your work while they can still write elsewhere in the namespace:

1. In **New folder**, turn off **Use the same access as the parent folder** before creating the folder. You own the folder and can share it after creation.
2. Open **Share**, add each group, select only **Discover** and **Read**, and select **Include contents**. Create your files inside the folder.
3. Check as a reader that you can open a file but cannot edit it or upload another one.

Each person who needs to own a separate folder must create their own. Ownership gives full access to that item only, not automatically to its contents.

Only the folder's owner can change **Use the same access as the parent folder** in **Share**. This option is available for folders inside shared namespaces, not namespace roots, files or **My files**. Turn it off and choose **Manage separately**. This stops permissions from the namespace and all folders above, including the right to share. It does not remove existing shares or owners on the folder or its contents. Review those separately, especially before assuming that others can no longer write.

Removing the last share leaves the folder independent. To restore parent access, turn the option back on, check the confirmation box and choose **Restore parent access**. Current parent permissions apply again, potentially restoring write and delete access. Nested independent folders stay independent.

Umbod checks permissions again before publishing uploads and replacements. A pending upload cannot bypass a loss of write access. Revoking access cannot recall bytes already delivered.

## What you can do with files

| Action | Rules |
| --- | --- |
| Upload | One file at a time, 10 MiB by default. A name that already exists is rejected, not overwritten |
| Preview | Markdown, PDF, and common image formats |
| Rename and move | You need Discover and Write on the item and its parent. Moves also require both rights on the destination and every descendant. Moves cannot change inherited permissions, cross namespaces or independent folder boundaries, or move a tree containing an independent folder |
| Delete | Files only. Folders cannot be deleted. An administrator can delete an empty shared namespace with no active uploads |

## Agents and files

On public MCP, a signed-in user and an enabled token have the same [filesystem tools](../reference/built-in-tools.md#filesystem-tools) and follow the same permission rules. A user login acts as that user. A named agent token acts as the agent, not the person who issued it. The agent has its own **My files**, even without shared access. MCP file deletion requires [client confirmation](../reference/built-in-tools.md#confirm-file-deletion) by default.

### Give a named agent access

A [named agent token](../self-host/operate.md#mcp-agent-tokens) starts with filesystem access off, even if its groups already have access.

1. Open **Administration → Access → Permissions → Filesystem** and select the agent. Sign in as a verified administrator or, in local development, use the configured simulated administrator. Changing group access still requires a verified administrator.
2. For individual items, turn on **Allow file and folder shares**. This includes existing shares with the agent’s current groups. Check its memberships first. No namespace assignment is needed.
3. For a whole shared namespace, review group access and set a direct permission if needed. **No access** removes the direct assignment but cannot cancel a group grant. Namespace permissions stop at independently managed folders.
4. Choose **Enable Filesystem** and **Save permissions**. You can stage assignments and the item switch while Filesystem is off. Turning off only item shares leaves the agent's own files and namespace access intact.

**Check:** verify that **Enable filesystem access over MCP** is on under **System settings → Filesystem**. With the token, call `filesystem_browse` on public `/mcp`. Use `home` for the agent’s private folder, `namespaces` for that folder and accessible shared namespaces, or `shared_with_me` for shared items.

**Removing namespace access does not remove ownership.** Discover and Write on a folder are enough to create or upload there, even without **Include contents**. The creator owns each new item and keeps all five rights on it even if the parent becomes hidden. Use the item ID to open it. Replacing content does not change ownership. To block the agent, turn off **Enable Filesystem** or revoke its token. Neither erases grants or files.

## If a file or location is missing

1. Check **Files → Locations** as the affected user, not as an administrator.
2. For a shared namespace: check the group's permission and that you chose **Save permissions**.
3. For a share: check Discover and any required [agent activation](#give-a-named-agent-access). **Shared with me** lists discoverable items shared with you or your groups, not items you own or every descendant. Open the shared folder to find its contents.
4. If **Upload file** or **New folder** is unavailable, check Write on the destination.
