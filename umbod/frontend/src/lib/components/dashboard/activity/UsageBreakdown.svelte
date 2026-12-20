<script lang="ts">
  import type { Usage } from '#lib/dashboard/activity/domain/activity-schemas.js';
  import MeasureValue from './MeasureValue.svelte';

  let { usage }: { usage: Usage } = $props();
</script>

<dl class="facts">
  <div><dt>Total tokens</dt><dd><MeasureValue measure={usage.total_tokens} /></dd></div>
  <div><dt>Input</dt><dd><MeasureValue measure={usage.input_tokens} /></dd></div>
  <div><dt>Output</dt><dd><MeasureValue measure={usage.output_tokens} /></dd></div>
  <div><dt>Cache read · input</dt><dd><MeasureValue measure={usage.cache_read_input_tokens} /></dd></div>
  <div><dt>Cache write · input</dt><dd><MeasureValue measure={usage.cache_write_input_tokens} /></dd></div>
  <div><dt>Reasoning · output</dt><dd><MeasureValue measure={usage.reasoning_output_tokens} /></dd></div>
  <div><dt>Cost</dt><dd><span role="img" aria-label="Pricing unavailable" title="Pricing unavailable">—</span></dd></div>
</dl>
