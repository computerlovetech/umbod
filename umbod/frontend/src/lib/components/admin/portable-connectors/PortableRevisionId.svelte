<script lang="ts">
  import { shortRevision } from './portable-revision-feedback.js';

  let { revisionId }: { revisionId: string } = $props();
</script>

<code title={revisionId} aria-hidden="true">{shortRevision(revisionId)}</code><span class="full-id">{revisionId}</span>

<style>
  code { font: .82rem var(--admin-mono); }
  .full-id { clip-path: inset(50%); height: 1px; overflow: hidden; position: absolute; white-space: nowrap; width: 1px; }
</style>
