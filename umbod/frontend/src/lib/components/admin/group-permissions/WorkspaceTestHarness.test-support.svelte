<script lang="ts">
  import AdminShell from '../AdminShell.svelte';
  import Layout from './PermissionsLayoutHarness.test-support.svelte';
  import { permissionPickers } from './permission-catalogue.test-support.js';

  let { account }: { account: string } = $props();
</script>

<AdminShell activeItem="access" accountIdentity={{ kind: 'hidden' }} navigationScope="/admin/access">
  <Layout {account} {permissionPickers} mode="configured" />
</AdminShell>
