export function formText(data: FormData, name: string, missing = ''): string {
  const value = data.get(name);
  return value === null ? missing : typeof value === 'string' ? value : '';
}

export function hasFileInTextField(data: FormData, name: string): boolean {
  const value = data.get(name);
  return value !== null && typeof value !== 'string';
}
