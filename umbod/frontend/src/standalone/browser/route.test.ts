import { expect, test } from 'vitest';
import { browserInteractionId } from './route.js';

const id = 'a0cb9a25-f916-4976-a09c-b19449d1709c';
const path = `/api/admin/connector-deletion-reviews/${id}/review`;

test('takes only the opaque interaction ID from a browser review path', (): void => {
  expect(browserInteractionId(new URL(path, 'https://workspace.example'))).toBe(id);
});

test.each([
  `${path}?decision=approve`, `${path}#other`, `${path}/more`, path.replace(id, 'bad'),
  path.replace(id, id.replace('-4976', '-1976')), path.replace('/review', '/decision')
])('rejects invalid review URL %s', (input): void => {
  expect(browserInteractionId(new URL(input, 'https://workspace.example'))).toBeUndefined();
});
