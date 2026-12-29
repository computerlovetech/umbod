import type { CollectionPage, PageRequest } from '#lib/collection-page.js';
import type { BrowseResult, UpdateNode, UpdateDescription, Breadcrumbs, CreatedFolder, CreateFolder, FileUpload, NodeSummary, BeginUpload, UploadSession, UploadTransfer } from './domain/schemas';

export interface FilesystemApi {
  listNamespaces(signal?: AbortSignal): Promise<import('./domain/schemas').FilesystemNamespace[]>;
  listSharedWithMe(signal?: AbortSignal): Promise<NodeSummary[]>;
  listSharedWithMePage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<NodeSummary>>;
  getHome(signal?: AbortSignal): Promise<NodeSummary>;
  browse(target: string | null, signal?: AbortSignal): Promise<BrowseResult>;
  getNode(id: string, signal?: AbortSignal): Promise<NodeSummary>;
  getBreadcrumbs(id: string, signal?: AbortSignal): Promise<Breadcrumbs>;
  listChildren(parentId: string, signal?: AbortSignal): Promise<NodeSummary[]>;
  listChildrenPage(parentId: string, request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<NodeSummary>>;
  createFolder(parentId: string, input: CreateFolder): Promise<CreatedFolder>;
  checkUpdateEligibility(id: string, signal?: AbortSignal): Promise<void>;
  updateNode(id: string, revision: number, input: UpdateNode): Promise<NodeSummary>;
  checkDescriptionEligibility(id: string, signal?: AbortSignal): Promise<void>;
  updateDescription(id: string, revision: number, input: UpdateDescription): Promise<NodeSummary>;
  checkDeleteEligibility(id: string, signal?: AbortSignal): Promise<void>;
  deleteFile(id: string, revision: number): Promise<void>;
  beginUpload(parentId: string, input: BeginUpload): Promise<UploadSession>;
  transferUpload(session: UploadSession, file: File): Promise<void>;
  completeUpload(session: UploadSession): Promise<NodeSummary>;
  uploadFile(parentId: string, input: FileUpload): Promise<NodeSummary>;
}

export interface UploadTransferPort {
  transfer(descriptor: UploadTransfer, file: File, sessionId: string): Promise<void>;
}

export interface NodeSharingApi {
  inspectAccess(id: string, recipientType?: import('./domain/sharing').SharingRecipientType, signal?: AbortSignal): Promise<import('./domain/sharing').NodeAccess>;
  setInheritance(id: string, revision: string, body: import('./domain/sharing').SetInheritance): Promise<import('./domain/sharing').NodeAccess>;
  replaceAccess(id: string, revision: string, body: import('./domain/sharing').ReplaceAccess, recipientType: import('./domain/sharing').SharingRecipientType): Promise<import('./domain/sharing').NodeAccess>;
  searchRecipients(id: string, query: string, recipientType?: import('./domain/sharing').SharingRecipientType, signal?: AbortSignal): Promise<import('./domain/sharing').SharingRecipientSearchResult>;
}

export interface FilesApi {
  readonly filesystem: FilesystemApi;
  readonly sharing: NodeSharingApi;
}
