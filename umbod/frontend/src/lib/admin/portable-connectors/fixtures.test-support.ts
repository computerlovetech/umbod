import type { z } from 'zod';
import type { portableRevisionReportSchema, PortableRevisionPair, PortableRevisionReceipt, PortableRevisionReport, PortableRevisionStatus } from './domain/revision.js';
import type { PortableConnectorConfiguration, PortableConnectorSummary } from './domain/schemas.js';

export const submittedConnector: PortableConnectorSummary = {
  connector_id: '6a31e80e-b646-4cb5-9b32-d59dd6281d9b',
  name: 'Configuration probe',
  description: 'A submitted connector for verifying its configuration.',
  configured: false,
  status: 'inactive'
};

export const unconfiguredConnector: PortableConnectorConfiguration = {
  connector: submittedConnector,
  fields: [
    { name: 'workspace', label: 'Workspace', required: true, min_length: 1, max_length: 80, choices: [] },
    { name: 'mode', label: 'Mode', required: true, min_length: 1, max_length: 10, choices: ['preview', 'review'] }
  ],
  configuration: null
};

export const revisionPair: PortableRevisionPair = {
  expected_active_revision_id: 'ab131e80-4b64-4cb5-9b32-d59dd6281d9b',
  candidate_revision_id: 'bb231e80-4b64-4cb5-9b32-d59dd6281d9b'
};

export const availableRevision: PortableRevisionStatus = {
  active_revision_id: revisionPair.expected_active_revision_id,
  candidate_revision_id: revisionPair.candidate_revision_id,
  published: true,
  authoring_enabled: true
};

export const revisionReport: PortableRevisionReport = {
  active_revision_id: availableRevision.active_revision_id,
  candidate_revision_id: revisionPair.candidate_revision_id,
  tools: {
    added: [], removed: [],
    changed: [{
      operation_name: 'lookup_record',
      fields: [
        { field: 'description', before: 'Find a record.', after: 'Find a <b>localized</b> record.' },
        { field: 'input_schema', before: { type: 'object' }, after: { type: 'object', required: ['language'] } },
        { field: 'output_schema', before: null, after: { type: 'object' } }
      ]
    }]
  },
  configuration: { schema_changed: false, saved_configuration: 'not_required' },
  blockers: [],
  prompts: 'unsupported',
  resources: 'unsupported',
  runtime_checks: 'not_run'
};

export const unchangedRejectedRevisionReport = {
  ...revisionReport,
  tools: { added: [], removed: [], changed: [] },
  configuration: { schema_changed: false, saved_configuration: 'rejected' },
  blockers: [{ code: 'saved_configuration_rejected' }]
} satisfies z.input<typeof portableRevisionReportSchema>;

export const revisionReceipt: PortableRevisionReceipt = {
  connector_id: submittedConnector.connector_id,
  previous_active_revision_id: revisionPair.expected_active_revision_id,
  active_revision_id: revisionPair.candidate_revision_id
};

export const appliedRevision: PortableRevisionStatus = {
  ...availableRevision, active_revision_id: revisionPair.candidate_revision_id, candidate_revision_id: null
};
