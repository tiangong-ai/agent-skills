export type AcquireMode = "auto" | "http" | "headless" | "headed";

export type AcquireKind = "auto" | "file" | "page";

export type AcquireStatus =
  | "ok"
  | "escalation_required"
  | "awaiting_human"
  | "error";

export type ChallengeKind =
  | "captcha"
  | "auth"
  | "waf"
  | "html_interstitial"
  | "none";

export interface ExtractedLink {
  href: string;
  text: string;
  downloadAttr: string | null;
  guessedExt: string | null;
}

export interface ChallengeSignal {
  detected: boolean;
  kind: ChallengeKind;
  reasons: string[];
}

export interface FileInspectionResult {
  ok: boolean;
  detectedFormat: string;
  isHtml: boolean;
  bytes: number;
  errorCode?: string;
  reason?: string;
}

export interface AcquireAttempt {
  mode: "http" | "headless" | "headed";
  outcome: "ok" | "escalation_required" | "awaiting_human" | "error";
  durationMs: number;
  httpStatus?: number;
  errorCode?: string;
  reason?: string;
}

export interface AcquireManifest {
  schemaVersion: "web-resource-acquire.manifest.v1";
  runId: string;
  requestedUrl: string;
  finalUrl: string;
  modeUsed: "http" | "headless" | "headed";
  kind: "file" | "page";
  savedPath: string;
  sha256: string;
  bytes: number;
  contentType: string | null;
  detectedFormat: string;
  accessBasis: "public_http" | "headless_browser" | "user_authorized_browser";
  parentDoi?: string;
  acquiredAt: string;
  httpStatus?: number;
  timingsMs: {
    total: number;
  };
}

export interface NetworkResourceEntry {
  url: string;
  status?: number;
  mimeType: string | null;
  resourceType: string;
  guessedExt: string | null;
  isDocumentCandidate: boolean;
}

export interface SavedFileOutput {
  path: string;
  filename: string;
  sha256: string;
  bytes: number;
  detectedFormat: string;
  contentType: string | null;
}

export interface SavedPageOutput {
  title: string;
  htmlPath?: string;
  textPath?: string;
  markdownPath?: string;
  linksPath?: string;
  networkLinksPath?: string;
  aiTargeted?: boolean;
  strippedBlocks?: number;
  textPreview: string;
  textLength: number;
  links: ExtractedLink[];
}

export interface AcquireResult {
  status: AcquireStatus;
  runId: string;
  requestedUrl: string;
  finalUrl?: string;
  modeRequested: AcquireMode;
  modeUsed?: "http" | "headless" | "headed";
  recommendedMode?: "headless" | "headed";
  errorCode?: string;
  reason?: string;
  challenge?: ChallengeSignal;
  file?: SavedFileOutput;
  page?: SavedPageOutput;
  discoveredLinks?: ExtractedLink[];
  networkResources?: NetworkResourceEntry[];
  manifestPath?: string;
  tmpDir?: string;
  snapshotPath?: string;
  watchDir?: string;
  nextCommand?: string;
  nextArgv?: string[];
  attempts: AcquireAttempt[];
  timingsMs: {
    total: number;
  };
}

export interface FetchOptions {
  url: string;
  outDir: string;
  mode: AcquireMode;
  kind: AcquireKind;
  filename?: string;
  expectedExt?: string;
  clickSelector?: string;
  clickText?: string;
  waitSelector?: string;
  waitMs: number;
  timeoutSec: number;
  maxTotalSec?: number;
  maxBytes: number;
  allowHeaded: boolean;
  notify: boolean;
  watchDir?: string;
  expectedFilename?: string;
  waitTimeoutSec: number;
  parentDoi?: string;
  browserBin?: string;
  profileDir?: string;
  browserApp?: string;
  cdpUrl?: string;
  aiTargeted: boolean;
  captureNetwork: boolean;
  allowPrivateIp: boolean;
  logFile?: string;
  headers: Record<string, string>;
  savePage: boolean;
  overwrite: boolean;
  keepTmp: boolean;
}

export interface HeadedSnapshotEntry {
  name: string;
  size: number;
  mtimeMs: number;
}

export interface HeadedSnapshot {
  schemaVersion: "web-resource-acquire.snapshot.v1";
  runId: string;
  createdAt: string;
  requestedUrl: string;
  watchDir: string;
  expectedFilename?: string;
  entries: HeadedSnapshotEntry[];
}
