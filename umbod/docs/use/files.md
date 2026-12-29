---
description: Give groups a shared file workspace, share single files and folders, and let agents read and write them.
---

# Files

People and agents work on the same files. Files live in namespaces:

| Namespace | Who has access |
| --- | --- |
| **My files** | Only you. Created the first time you use it |
| A shared namespace | The groups an administrator assigns |

Use a shared namespace when a group needs the same files. Use a share when one person or group needs one file or folder.

## Create a shared namespace

You need to be an administrator.

1. Open **Administration → Access → Shared namespaces** and choose **+**. Give it a name and, optionally, a description.
2. Open **Administration → Access → Permissions → Filesystem** and select a group.
3. Choose **Read** or **Read and write** for the namespace.
4. Choose **Save permissions**.

A new namespace has no group access until you finish steps 2 to 4.

**Check:** sign in as a member of the group and find the namespace under **Files → Shared namespaces**.

To delete an empty shared namespace, select it under **Administration → Access → Shared namespaces** and choose **Delete**. Check the name, ID and both revisions before approving. This permanently removes the root, description and all group grants. Cancel to leave them unchanged.

| Permission | Allows |
| --- | --- |
| Read | Browse and read |
| Read and write | Also create, upload, rename, move, edit descriptions, and delete files |

Administrators manage namespaces without seeing their contents. To browse one, you need to be in an assigned group yourself.

## Share a file or folder

1. Open the item's actions and choose **Share**.
2. Add groups or users and choose their permission.
3. For a folder, **Include contents** extends this share to existing and future contents, stopping at any independent folder.

**Check:** the recipient finds the item under **Files → Shared with me**.

Permissions add up. A read-only share cannot take away write access from a namespace or another share.

## Manage access to a shared folder separately

To give colleagues read-only access to your work while they can still write elsewhere in the namespace:

1. In **New folder**, turn off **Use the same access as the parent folder** before creating the folder. You own the folder and can share it after creation.
2. Open **Share**, add each group, select only **Discover** and **Read**, and select **Include contents**. Create your files inside the folder.
3. Check as a reader that you can open a file but cannot edit it or upload another one.

Each person who needs to own a separate folder must create their own. Ownership gives full access to that item only, not automatically to its contents.

Only the folder's owner can change **Use the same access as the parent folder** in **Share**. This option is available for folders inside shared namespaces, not namespace roots, files or **My files**. Turn it off and choose **Manage separately**. This stops permissions from the namespace and all folders above, including the right to share. It does not remove existing shares or owners on the folder or its contents. Review those separately, especially before assuming that others can no longer write.

Removing the last share leaves the folder independent. To restore parent access, turn the option back on, check the confirmation box and choose **Restore parent access**. Current parent permissions apply again, potentially restoring write and delete access. Nested independent folders stay independent.

Umbod checks permissions again before publishing uploads and replacements. A pending upload cannot bypass a loss of write access. Revoking access cannot recall data already delivered or stop requests already in flight.

## What you can do with files

| Action | Rules |
| --- | --- |
| Upload | One file at a time, 10 MiB by default. A name that already exists is rejected, not overwritten |
| Preview | Markdown, PDF, and common image formats |
| Rename and move | Rename in place. Moves must stay in the same namespace and cannot cross an independent folder boundary. You cannot move an independent folder or a folder containing one |
| Delete | Files only. Folders cannot be deleted. An administrator can delete an empty shared namespace with no active uploads |

## Agents and files

Agents use the same files through the MCP endpoint, with the permissions of the signed-in user. They can browse, read, create, upload, rename, move, and share. Deleting a file asks the user for approval first.

The tools are described in [Built-in MCP tools](../reference/built-in-tools.md#filesystem-tools), and the HTTP endpoints in the [REST API](../reference/rest-api.md#files).

## If a file or location is missing

1. Check **Files → Locations** as the affected user, not as an administrator.
2. For a shared namespace: check the group's permission and that you chose **Save permissions**.
3. For a share: check that it still exists. **Shared with me** lists only items shared directly, so open the shared folder to find its contents.
4. If **Upload file** or **New folder** is unavailable, the user has read access only.
