export function normalizeTextareaValue(value: string): string {
  return value.replace(/\r\n?/g, '\n');
}

export function restoreTextareaLineEndings(previous: string, input: string): string {
  if (!previous.includes('\r')) return input;
  const normalized = normalizeTextareaValue(previous);
  const commonLength = Math.min(normalized.length, input.length);
  let prefix = 0;
  while (prefix < commonLength && normalized[prefix] === input[prefix]) prefix++;

  let suffix = 0;
  while (suffix < commonLength - prefix && normalized[normalized.length - suffix - 1] === input[input.length - suffix - 1]) suffix++;

  let originalPrefix = prefix;
  let originalSuffix = suffix;
  let removedCharacters = 0;
  for (const match of previous.matchAll(/\r\n/g)) {
    const offset = match.index - removedCharacters++;
    if (offset < prefix) originalPrefix++;
    else if (offset >= normalized.length - suffix) originalSuffix++;
  }

  return previous.slice(0, originalPrefix) + input.slice(prefix, input.length - suffix) + previous.slice(previous.length - originalSuffix);
}
