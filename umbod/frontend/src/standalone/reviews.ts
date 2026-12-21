import { mount, type Component } from 'svelte';
import { z } from 'zod';
import DeletionReview from '#lib/components/deletion-review/DeletionReview.svelte';
import { createReviewState } from '#lib/components/deletion-review/create-review-state.js';
import { reviewPaths } from '#lib/components/deletion-review/infrastructure/client.js';
import { referenceSchema as deletion, type Reference } from '#lib/components/deletion-review/domain/review.js';
import PersonalOAuthReview from '#lib/components/personal-oauth-review/PersonalOAuthReview.svelte';
import { createPersonalReviewState } from '#lib/components/personal-oauth-review/create-review-state.js';
import { referenceSchema as personal } from '#lib/components/personal-oauth-review/domain/review.js';

const embedded = z.strictObject({
  status: z.literal('waiting_for_user'),
  mechanism: z.literal('embedded_review'),
  resource_uri: z.literal('ui://umbod/connector-setup/index.html'),
  expires_at: z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/)
});

type Input = { mechanism: 'browser_review'; path: string } | { mechanism: 'embedded_review'; content: unknown };
type Render = (target: HTMLElement) => ReturnType<typeof mount>;

function review<State extends object, Props extends Record<string, unknown>>(registration: {
  handoff: z.ZodType<string>;
  path: string;
  identifier: z.ZodType<string>;
  component: Component<Props>;
  createState: () => State;
  props: (id: string, mechanism: Input['mechanism'], state: State) => Props;
}): (input: Input) => Render | undefined {
  const envelope = z.object({ result: registration.handoff });
  let state: State | undefined;
  return (input) => {
    const id = input.mechanism === 'embedded_review'
      ? envelope.safeParse(input.content).data?.result
      : registration.identifier.safeParse(input.path.split('/').at(-2)).data;
    if (!id) return;
    if (input.mechanism === 'browser_review' && input.path !== `${registration.path}/${id}/review`) return;
    return (target) => {
      state ??= registration.createState();
      const props = registration.props(id, input.mechanism, state);
      return mount(registration.component, { target, props });
    };
  };
}

function deletionReview(operation: Reference['operation']): (input: Input) => Render | undefined {
  return review({
    handoff: z.strictObject({
      operation: z.literal(operation),
      result: embedded.extend({ interaction_id: deletion.shape.interactionId })
    }).transform(({ result }) => result.interaction_id),
    path: '/api' + reviewPaths[operation],
    identifier: deletion.shape.interactionId,
    component: DeletionReview,
    createState: createReviewState,
    props: (interactionId, mechanism, state) => ({ interactionId, operation, mechanism, state })
  });
}

export function createReviewResolver(): (input: Input) => Render | undefined {
  const reviews = [
    deletionReview('delete_connector'),
    deletionReview('delete_group'),
    review({
      handoff: z.strictObject({
        operation: z.enum(['prepare_connector_setup', 'update_connector_configuration', 'recover_setup']),
        result: embedded.extend({
          setup_id: personal.shape.setupId,
          expires_at: embedded.shape.expires_at.refine((value) => Date.parse(value) > Date.now()),
          personal_oauth: z.strictObject({
            impact: z.enum(['new_connector', 'replacement_unpublishes_and_requires_reauthorization']),
            prefill: z.object({}), metadata: z.object({})
          })
        })
      }).refine(({ operation, result }) => operation === 'recover_setup'
        || (operation === 'prepare_connector_setup') === (result.personal_oauth.impact === 'new_connector')
      ).transform(({ result }) => result.setup_id),
      path: '/api/admin/connector-proposals',
      identifier: personal.shape.setupId,
      component: PersonalOAuthReview,
      createState: createPersonalReviewState,
      props: (setupId, mechanism, state) => ({ setupId, mechanism, state })
    })
  ];
  return (input) => {
    const matches = reviews.map((resolve) => resolve(input)).filter((render) => !!render);
    if (matches.length === 1) return matches[0];
  };
}
