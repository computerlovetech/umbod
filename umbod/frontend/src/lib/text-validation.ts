export function hasAsciiControlCharacters(value: string): boolean {
  for (const character of value) {
    const code = character.charCodeAt(0);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

export function hasNonBlankBackendText(value: string): boolean {
  for (const character of value) {
    const code = character.charCodeAt(0);
    if (code >= 0x1c && code <= 0x1f) continue;
    if (!/\p{White_Space}/u.test(character)) return true;
  }
  return false;
}
