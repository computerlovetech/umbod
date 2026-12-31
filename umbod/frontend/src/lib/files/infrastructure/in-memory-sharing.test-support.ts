import { HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import type { NodeSharingApi } from '../api';
import type { NodeSummary } from '../domain/schemas';
import { recipientKey, nodeAccessSchema, savedAccessSchema, setInheritanceSchema, type SetInheritance, replaceAccessSchema, sharingRecipientSchema, sharingRecipientSearchSchema, sharingRecipientSearchResultSchema, sharingRecipientTypeSchema, type SharingRecipientType, type NodeAccess, type ReplaceAccess, type SharingRecipient, type SharingRecipientSearchResult } from '../domain/sharing';

export class InMemoryNodeSharing implements NodeSharingApi {
  private readonly access = new Map<string, NodeAccess>();
  private recipients: SharingRecipient[] = [];

  constructor(private readonly canShare: (id: string) => boolean = () => true, private readonly visibility: (id: string) => NodeSummary['visible_to'] = () => ({ type: 'restricted' })) {}

  configure = (access: NodeAccess, recipients: SharingRecipient[]): void => {
    this.access.set(access.node_id, nodeAccessSchema.parse(access));
    this.recipients = sharingRecipientSchema.array().parse(recipients);
  };

  available = (id: string): boolean => this.canShare(id) && this.access.has(id);

  revoke = (id: string): void => { this.access.delete(id); };

  inspectAccess = async (id: string, recipientType?: SharingRecipientType, signal?: AbortSignal): Promise<NodeAccess> => {
    signal?.throwIfAborted();
    if (recipientType !== undefined) sharingRecipientTypeSchema.parse(recipientType);
    const access = this.access.get(id);
    if (!access || !this.canShare(id)) throw new HttpError(403, 'Forbidden', {});
    return nodeAccessSchema.parse({ ...access, grants: access.grants.filter((grant) => recipientType === undefined || grant.recipient.type === recipientType), blocked_recipients: access.blocked_recipients.filter((recipient) => recipientType === undefined || recipient.type === recipientType) });
  };

  searchRecipients = async (id: string, query: string, recipientType?: SharingRecipientType, signal?: AbortSignal): Promise<SharingRecipientSearchResult> => {
    const parsed = sharingRecipientSearchSchema.safeParse({ query, recipient_type: recipientType });
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    const access = await this.inspectAccess(id, parsed.data.recipient_type, signal);
    const normalizedQuery = this.normalizeSearchText(parsed.data.query);
    const matches = this.recipients.filter((recipient) =>
      (parsed.data.recipient_type === undefined || recipient.type === parsed.data.recipient_type)
      && (recipient.type !== 'managed' || access.managed_kinds.includes(recipient.target.kind))
      && !access.blocked_recipients.some((blocked) => recipientKey(blocked) === recipientKey(recipient))
      && (this.normalizeSearchText(recipient.label).includes(normalizedQuery) || recipient.type === 'group' && this.normalizeSearchText(recipient.group_id).includes(normalizedQuery))
    );
    return sharingRecipientSearchResultSchema.parse({ recipients: matches.slice(0, 50), has_more: matches.length > 50 });
  };

  private normalizeSearchText(value: string): string { return value.trim().replace(/\s+/g, ' ').toLowerCase(); }

  setInheritance = async (id: string, revision: string, body: SetInheritance): Promise<NodeAccess> => {
    const current = await this.inspectAccess(id);
    if (!current.can_edit_inheritance || current.inheritance === null) throw new HttpError(403, 'Forbidden', {});
    if (revision !== current.revision) throw new HttpError(412, 'Conflict', {});
    const { inheritance } = setInheritanceSchema.parse(body);
    if (inheritance === current.inheritance) return current;
    const updated = nodeAccessSchema.parse({ ...current, inheritance, revision: current.revision + '-next' });
    this.access.set(id, updated);
    return updated;
  };

  replaceAccess = async (id: string, revision: string, body: ReplaceAccess, recipientType: SharingRecipientType): Promise<NodeAccess> => {
    sharingRecipientTypeSchema.parse(recipientType);
    const current = await this.inspectAccess(id);
    const parsed = replaceAccessSchema.parse(body);
    if (revision !== current.revision) throw new HttpError(412, 'Conflict', {});
    const grants = parsed.grants.map(({ recipient, permissions, recursive }) => {
      if (recipient.type !== recipientType || current.blocked_recipients.some((blocked) => recipientKey(blocked) === recipientKey(recipient))) throw new HttpError(422, 'Invalid recipient', {});
      const known = this.recipients.find((candidate) => recipientKey(candidate) === recipientKey(recipient));
      if (!known || known.type === 'managed' && !current.managed_kinds.includes(known.target.kind)) throw new HttpError(422, 'Invalid recipient', {});
      return { recipient: known, permissions, recursive };
    });
    const result = nodeAccessSchema.parse({ ...current, grants: [...current.grants.filter((grant) => grant.recipient.type !== recipientType), ...grants], revision: current.revision + '-next' });
    this.access.set(id, result);
    return savedAccessSchema.parse({
      ...await this.inspectAccess(id, recipientType),
      visible_to: this.visibility(id)
    });
  };
}
