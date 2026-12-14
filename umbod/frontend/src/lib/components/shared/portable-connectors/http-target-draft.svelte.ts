import {
  allowedAuthentication, credentialFields, httpsOriginSchema, httpAuthenticationTypeSchema, includesRequiredScopes, oauthFields,
  type HttpAuthenticationType, type HttpRequirements, type OAuthCredentials, type TokenField
} from '#lib/portable-http.js';

export class HttpTargetDraft {
  #origin = $state('');
  #authenticationType = $state<HttpAuthenticationType>('none');
  #tokens = $state.raw<Record<string, string>>({});

  #endpoint = $state('');
  #scopeText = $state('');
  #clientId = $state('');
  #clientSecret = $state('');
  readonly allowed: readonly HttpAuthenticationType[];

  constructor(
    readonly requirements: HttpRequirements,
    origin: string,
    authentication: HttpAuthenticationType,
    private readonly changed: (field: 'origin' | 'authentication_type' | 'token', slot?: string) => void,
    previous?: { token_endpoint?: string | null; scopes?: string[] }
  ) {
    this.#origin = origin;
    this.allowed = allowedAuthentication(requirements);
    this.#authenticationType = this.allowed.includes(authentication) ? authentication : this.allowed[0];
    this.#endpoint = previous?.token_endpoint ?? '';
    this.#scopeText = (previous?.scopes ?? requirements.scopes ?? []).join(' ');
  }

  get origin(): string { return this.#origin; }
  get authenticationType(): HttpAuthenticationType { return this.#authenticationType; }
  get destination(): string | undefined { return httpsOriginSchema.safeParse(this.origin).data; }
  get originInvalid(): boolean { return !!this.origin && !this.destination; }
  get scopeText(): string { return this.#scopeText; }
  get oauth(): OAuthCredentials {
    return {
      token_endpoint: this.#endpoint, client_id: this.#clientId, client_secret: this.#clientSecret,
      scopes: this.#scopeText.trim() ? this.#scopeText.trim().split(/\s+/) : []
    };
  }
  get valid(): boolean {
    if (!this.destination || !this.allowed.includes(this.authenticationType)) return false;
    if (this.authenticationType !== 'oauth2') return !this.credentials.some(({ error }) => error);
    return !this.oauthError('token_endpoint') && !this.oauthError('scopes') &&
      !this.oauthError('client_id') && !this.oauthError('client_secret');
  }

  oauthError(field: keyof OAuthCredentials): string | undefined {
    const input = this.oauth;
    if (field === 'scopes' && !includesRequiredScopes(this.requirements, input.scopes)) return 'Include all required scopes.';
    if (oauthFields[field].safeParse(input[field]).success) return undefined;
    switch (field) {
      case 'token_endpoint': return 'Enter a public HTTPS token endpoint with a safe path and no port, query, credentials, or fragment.';
      case 'scopes': return 'Enter up to 32 unique space-separated scopes of 1–128 letters, digits or . _ : / - characters.';
      case 'client_id': return 'Enter a client ID without spaces or colons.';
      case 'client_secret': return 'Enter a client secret without spaces.';
    }
  }

  changeOAuth = (field: keyof OAuthCredentials, value: string): void => {
    if (this.authenticationType !== 'oauth2' || !this.destination) return;
    switch (field) {
      case 'token_endpoint':
        if (this.#endpoint === value) return;
        this.#endpoint = value;
        this.clearToken();
        break;
      case 'scopes':
        this.#scopeText = value;
        break;
      case 'client_id':
        if (this.#clientId !== value) this.#clientSecret = '';
        this.#clientId = value;
        break;
      case 'client_secret': this.#clientSecret = value; break;
    }
    this.changed('token', field);
  };
  protected get credentials(): TokenField[] {
    return credentialFields(this.authenticationType, this.requirements.token_headers, this.#tokens);
  }
  get fields(): TokenField[] {
    return this.credentials.map((field) => field.value ? field : { ...field, error: undefined });
  }

  changeOrigin = (value: string): void => {
    if (this.origin === value) return;
    this.#origin = value;
    this.clearToken();
    this.changed('origin');
  };

  changeAuthentication = (value: string): void => {
    if (this.authenticationType === value) return;
    const type = httpAuthenticationTypeSchema.safeParse(value);
    if (!type.success || !this.allowed.includes(type.data)) return;
    this.#authenticationType = type.data;
    this.clearToken();
    this.changed('authentication_type');
  };

  changeToken = (slot: string, value: string): void => {
    if (!this.destination || !this.credentials.some((field) => field.slot === slot)) return;
    this.#tokens = { ...this.#tokens, [slot]: value };
    this.changed('token', slot);
  };

  clearToken(): void {
    this.#tokens = {};
    this.#clientId = '';
    this.#clientSecret = '';
  }
}
