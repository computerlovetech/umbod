<script lang="ts">
  import Select from './Select.svelte';
  import type { SelectTestModel } from './select.test-support.svelte';

  let { model, mode }: { model: SelectTestModel; mode: 'search' | 'button' | 'freeText' } = $props();
</script>

<dialog open>
  <form>
    <fieldset disabled={model.fieldsetDisabled}>
      <Select options={model.options} label="Choice" id="test-choice" name="choice" value={model.value} onchange={model.select} disabled={model.disabled} search={mode === 'search' ? model.search : undefined} freeText={mode === 'freeText' ? model.freeText : undefined} emptyMessage="Nothing matches" />
    </fieldset>
    <button type="button">Outside</button>
  </form>
</dialog>
