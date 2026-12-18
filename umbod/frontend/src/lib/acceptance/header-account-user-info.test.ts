import { describe, expect, test } from 'vitest';

import { createHeaderAccountUserInfoBoundary } from '../header/accountIdentity';

describe('header account user info acceptance', (): void => {
  test('hides the account area when no identity is available', (): void => {
    const boundary = createHeaderAccountUserInfoBoundary();
    expect(boundary.viewHeaderAccountIdentity(null)).toStrictEqual({ kind: 'hidden' });
  });

  test('shows only the current account identity when the user changes', (): void => {
    const boundary = createHeaderAccountUserInfoBoundary();
    const profile = {
      id: 'user-123', email: 'alex@example.com', name: 'Alex Morgan', roles: ['admin'], groups: ['staff']
    };
    const previous = boundary.viewHeaderAccountIdentity(profile);
    const current = boundary.viewHeaderAccountIdentity({
      id: 'user-456', email: 'sam@example.com', name: 'Sam Rivera'
    });

    expect(previous).toStrictEqual({
      kind: 'visible', name: 'Alex Morgan', email: 'alex@example.com', picture: null,
      hiddenValues: { id: 'user-123' }
    });
    expect(current).toStrictEqual({
      kind: 'visible', name: 'Sam Rivera', email: 'sam@example.com', picture: null,
      hiddenValues: { id: 'user-456' }
    });
  });

  test('preserves the email when the name is unknown', (): void => {
    const boundary = createHeaderAccountUserInfoBoundary();
    expect(boundary.viewHeaderAccountIdentity({
      id: 'user-123', email: 'alex@example.com', name: 'unknown'
    })).toStrictEqual({
      kind: 'visible', name: 'unknown', email: 'alex@example.com', picture: null,
      hiddenValues: { id: 'user-123' }
    });
  });

  test.each([
    { name: 'Alex Morgan', email: 'alex@example.com' },
    { name: 'unknown', email: null }
  ])('preserves the profile picture with email $email', ({ name, email }): void => {
    const boundary = createHeaderAccountUserInfoBoundary();
    const picture = 'https://example.com/alex.png';
    expect(boundary.viewHeaderAccountIdentity({ id: 'user-123', email, name, picture })).toStrictEqual({
      kind: 'visible', email, name, picture, hiddenValues: { id: 'user-123' }
    });
  });
});
